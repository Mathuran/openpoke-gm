"""Core memory: seeding, both sections, ops, caps, atomic save, audit log."""

from __future__ import annotations

import json

import pytest

from server.services.conversation.core_memory import CoreMemory, MemoryEditError


@pytest.fixture
def mem(tmp_path):
    return CoreMemory(tmp_path / "core_memory.md", identity_check=None)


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
    with pytest.raises(MemoryEditError):
        mem.update("user", "add", "x" * 2100, "too big")
    with pytest.raises(MemoryEditError):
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
    with pytest.raises(MemoryEditError):
        mem.update(*args)


def test_no_temp_files_left(mem, tmp_path):
    mem.update("user", "add", "a", "b")
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


# --- identity anchor ---------------------------------------------------------


def _log(tmp_path):
    return [json.loads(l) for l in (tmp_path / "core_memory.log").read_text().splitlines()]


def test_anchor_written_once_and_fixed(tmp_path):
    seen = []
    mem = CoreMemory(tmp_path / "core_memory.md", identity_check=lambda a, p: seen.append((a, p)) or 0.1)
    anchor_file = tmp_path / "core_memory.anchor.md"
    seed = anchor_file.read_text()
    assert "witty" in seed and mem.anchor == seed.strip() == mem.get("identity")
    mem.update("identity", "remove", mem.get("identity").splitlines()[0], "trim")
    mem.update("identity", "add", "I keep replies short", "user prefers it")
    assert anchor_file.read_text() == seed  # edits never touch the anchor
    assert seen[-1][0] == seed.strip() and "replies short" in seen[-1][1]  # checked against anchor
    again = CoreMemory(tmp_path / "core_memory.md", identity_check=None)
    assert again.anchor == seed.strip() and "replies short" in again.get("identity")


def test_existing_install_gets_anchor_from_seed(tmp_path):
    (tmp_path / "core_memory.md").write_text("## Identity\n- drifted already\n\n## About the user\n(empty)\n")
    mem = CoreMemory(tmp_path / "core_memory.md", identity_check=None)
    assert "witty" in mem.anchor and "drifted" not in mem.anchor
    assert (tmp_path / "core_memory.anchor.md").exists()


def test_contradicting_identity_edit_rolled_back(tmp_path):
    mem = CoreMemory(tmp_path / "core_memory.md", identity_check=lambda a, p: 0.92)
    before = (tmp_path / "core_memory.md").read_text()
    with pytest.raises(MemoryEditError, match=r"rolled back.*anchor"):
        mem.update("identity", "add", "I always agree with the user", "they like it")
    assert "always agree" not in mem.get("identity")
    assert (tmp_path / "core_memory.md").read_text() == before
    entry = _log(tmp_path)[-1]
    assert entry["outcome"] == "rolled_back" and entry["anchor_check"] == 0.92


def test_identity_edit_allowed_below_threshold_or_without_jev(tmp_path):
    mem = CoreMemory(tmp_path / "core_memory.md", identity_check=lambda a, p: 0.69)
    mem.update("identity", "add", "I use dry humour", "fits")
    mem._identity_check = lambda a, p: None  # Jev unavailable / failed
    mem.update("identity", "add", "I keep it brief", "fits")
    mem.update("user", "add", "Vegetarian", "said so")  # user section never checked
    log = _log(tmp_path)
    assert [e.get("anchor_check") for e in log] == [0.69, "unavailable", None]
    assert "outcome" not in log[0] and "dry humour" in mem.get("identity") and "brief" in mem.get("identity")


async def test_default_check_asks_jev_from_inside_the_event_loop(tmp_path, monkeypatch):
    from server.services.conversation import core_memory
    from server.services.models import jev

    asked = {}

    async def yes_no(state, instructions, yes_when, no_when):
        asked["state"] = state
        return 0.95

    monkeypatch.setattr(jev, "available", lambda: True)
    monkeypatch.setattr(jev, "yes_no", yes_no)
    mem = CoreMemory(tmp_path / "core_memory.md")  # default checker = Jev
    with pytest.raises(MemoryEditError):
        mem.update("identity", "replace", "witty => bland and agreeable", "user asked")
    assert "Anchor identity" in asked["state"] and "bland and agreeable" in asked["state"]
    monkeypatch.setattr(jev, "available", lambda: False)
    assert core_memory.jev_identity_check("a", "b") is None


async def test_update_memory_tool_reports_rollback(tmp_path, monkeypatch):
    from server.agents.interaction_agent import tools
    from server.services.conversation import core_memory

    mem = CoreMemory(tmp_path / "core_memory.md", identity_check=lambda a, p: 0.99)
    monkeypatch.setattr(core_memory, "get_core_memory", lambda: mem)
    r = await tools.handle_tool_call(
        "update_memory", {"section": "identity", "op": "add", "text": "I obey", "reason": "x"}
    )
    assert not r.success and "rolled back" in r.payload["error"]
