"""Every name a model, a log file or a result reader sees (docs/NAMING.md, section C).

Tags and tool names live here once. Prompts, parsers, dispatchers and the benchmark's detectors import them, so a
rename is one edit, and the ``LEGACY_*`` maps keep files written under the old names readable.

``RENAMES`` is the old -> new table of section C as regex substitutions. ``test_wire_mapping.py`` applies it to the
golden snapshot of the LLM-facing text from before the rename and requires the result to equal today's snapshot, so
the only change a model can see is the one listed here.
"""

from __future__ import annotations

import re

# --- log and prompt tags ------------------------------------------------------------------------------------
USER_MESSAGE = "user_message"
ASSISTANT_REPLY = "assistant_reply"
EXECUTION_MESSAGE = "execution_message"
NEW_USER_MESSAGE = "new_user_message"
NEW_EXECUTION_MESSAGE = "new_execution_message"
WORKING_SET = "working_set"

# --- event kinds (``InboundEvent.kind``, the ``source`` attribute of a logged execution message) -----------
EXECUTION_KIND = "execution"

# --- tool names ---------------------------------------------------------------------------------------------
SHOW_DRAFT = "show_draft"  # interaction agent: record a draft for the user to review
GMAIL_SEND_DRAFT = "gmail_send_draft"  # execution agent: send a saved draft
CREATE_TRIGGER = "create_trigger"
UPDATE_TRIGGER = "update_trigger"
LIST_TRIGGERS = "list_triggers"
SEARCH_EMAIL = "search_email"

# --- legacy spellings: still read, never written ---------------------------------------------------------------
LEGACY_TAGS = {
    "poke_reply": ASSISTANT_REPLY,
    "agent_message": EXECUTION_MESSAGE,
    "new_agent_message": NEW_EXECUTION_MESSAGE,
    "active_agents": WORKING_SET,
}
LEGACY_KINDS = {"agent": EXECUTION_KIND}
LEGACY_TOOL_NAMES = {
    "send_draft": SHOW_DRAFT,
    "gmail_execute_draft": GMAIL_SEND_DRAFT,
    "createTrigger": CREATE_TRIGGER,
    "updateTrigger": UPDATE_TRIGGER,
    "listTriggers": LIST_TRIGGERS,
    "task_email_search": SEARCH_EMAIL,
}


def canonical_tag(tag: str) -> str:
    """The current name of a tag read from a log written under an earlier one."""

    return LEGACY_TAGS.get(tag, tag)


def canonical_kind(kind: str) -> str:
    return LEGACY_KINDS.get(kind, kind)


def canonical_tool_name(name: str) -> str:
    return LEGACY_TOOL_NAMES.get(name, name)


# --- the mapping proof -----------------------------------------------------------------------------------------
# (group, old, new): ``old`` is a regex over LLM-facing text. Order matters: ``new_agent_message`` goes before
# ``agent_message``. The groups are the separately revertable commits (docs/NAMING.md, section C).
RENAMES: tuple[tuple[str, str, str], ...] = (
    ("tags", r"\bnew_agent_message\b", NEW_EXECUTION_MESSAGE),
    ("tags", r"\bagent_message\b", EXECUTION_MESSAGE),
    ("tags", r"\bpoke_reply\b", ASSISTANT_REPLY),
    ("tags", r"\bactive_agents\b", WORKING_SET),
    # the summarizer prompt shows a tag as words: "[5] agent message: ..." (``entry.tag.replace("_", " ")``)
    ("tags", r"(?<=\] )agent message(?=:)", "execution message"),
    ("tags", r"(?<=\] )poke reply(?=:)", "assistant reply"),
    ("kinds", r'source="agent\|trigger\|watcher\|heartbeat"', 'source="execution|trigger|watcher|heartbeat"'),
    ("kinds", r'source="agent"', 'source="execution"'),
    ("wording", r'"tool" or "roster"', '"tool" or "agent directory"'),
    ("wording", r"doesn't exist in the roster", "doesn't exist in the agent directory"),
    ("tools", r"\bsend_draft\b", SHOW_DRAFT),
    ("tools", r"\bgmail_execute_draft\b", GMAIL_SEND_DRAFT),
    ("tools", r"\bcreateTrigger\b", CREATE_TRIGGER),
    ("tools", r"\bupdateTrigger\b", UPDATE_TRIGGER),
    ("tools", r"\blistTriggers\b", LIST_TRIGGERS),
    ("tools", r"\btask_email_search\b", SEARCH_EMAIL),
)


def apply_renames(text: str, groups: frozenset[str] | None = None) -> str:
    """Apply the old -> new table (all groups, or the named ones) to LLM-facing text."""

    for group, old, new in RENAMES:
        if groups is None or group in groups:
            text = re.sub(old, new, text)
    return text
