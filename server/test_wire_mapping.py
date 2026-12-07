"""The mapping proof: the wire rename changes what the models see only by the substitutions in ``wire.RENAMES``.

``testdata/golden_llm_text_pre_wire.json`` is the snapshot of every LLM-facing text taken before the rename (Gate 2's
head). Applying the old -> new table of docs/NAMING.md, section C, to it must give exactly today's snapshot, so a
stray edit to a prompt, a tool description or a tag is caught here, not in a paid benchmark run.
"""

from __future__ import annotations

import json
from pathlib import Path

from server import wire

TESTDATA = Path(__file__).parent / "testdata"
GROUPS = frozenset({"tags", "kinds", "tools", "wording"})

# Edits made after the rename, on purpose, each with the review finding that asked for it: (before, after).
# The only one: the text of an event is escaped like the history (the snapshot's event text is "<kind> <text> & more").
LATER_EDITS = (("<text> & more", "&lt;text&gt; &amp; more"),)  # S1-01 (docs/review/units/01-interaction-agent.md)


def _mapped(value: object) -> object:
    """Apply the renames to every string of a parsed snapshot (the raw JSON text escapes the quotes they match)."""

    if isinstance(value, str):
        renamed = wire.apply_renames(value, GROUPS)
        for before, after in LATER_EDITS:
            renamed = renamed.replace(before, after)
        return renamed
    if isinstance(value, dict):
        return {key: _mapped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mapped(item) for item in value]
    return value


def _flatten(value: object, prefix: str = "") -> dict[str, str]:
    if isinstance(value, dict):
        out: dict[str, str] = {}
        for key, item in value.items():
            out.update(_flatten(item, f"{prefix}.{key}"))
        return out
    if isinstance(value, list):
        out = {}
        for index, item in enumerate(value):
            out.update(_flatten(item, f"{prefix}[{index}]"))
        return out
    return {prefix: json.dumps(value, ensure_ascii=False)}


def test_the_golden_text_differs_from_before_the_rename_only_by_the_listed_renames():
    before = json.loads((TESTDATA / "golden_llm_text_pre_wire.json").read_text(encoding="utf-8"))
    actual = json.loads((TESTDATA / "golden_llm_text.json").read_text(encoding="utf-8"))
    want, got = _flatten(_mapped(before)), _flatten(actual)
    assert want.keys() == got.keys(), f"snapshot keys differ: {sorted(want.keys() ^ got.keys())}"
    changed = [key for key in want if want[key] != got[key]]
    assert not changed, f"LLM-facing text differs from the mapped pre-rename snapshot in: {changed}"


def test_the_later_edits_apply_somewhere():
    before = json.dumps(json.loads((TESTDATA / "golden_llm_text_pre_wire.json").read_text(encoding="utf-8")))
    for old, _new in LATER_EDITS:
        assert old in before


def test_the_rename_table_actually_renames_something():
    before = json.loads((TESTDATA / "golden_llm_text_pre_wire.json").read_text(encoding="utf-8"))
    assert _mapped(before) != before


def test_legacy_names_resolve_to_the_current_ones():
    assert wire.canonical_tag("poke_reply") == wire.ASSISTANT_REPLY  # vocab: allow V1 (legacy tag old logs still carry)
    assert wire.canonical_tag("agent_message") == wire.EXECUTION_MESSAGE
    assert wire.canonical_tag("new_agent_message") == wire.NEW_EXECUTION_MESSAGE
    assert wire.canonical_tag("user_message") == "user_message"
    assert wire.canonical_kind("agent") == wire.EXECUTION_KIND
    assert wire.canonical_tool_name("createTrigger") == wire.CREATE_TRIGGER
    assert wire.canonical_tool_name("task_email_search") == wire.SEARCH_EMAIL
    assert wire.canonical_tool_name("gmail_reply_to_thread") == "gmail_reply_to_thread"
