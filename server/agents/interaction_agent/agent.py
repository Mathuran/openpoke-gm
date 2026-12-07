"""Interaction agent helpers for prompt construction."""

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from ... import wire
from ...logging_config import logger
from ...services.execution import get_agent_directory
from ...services.execution.directory import AgentRecord
from ...services.execution.ranker import NEW, likely_matches, stage1

WORKING_SET_K = 8
WORKING_SET_CAP = 12
# Pins are capped so a busy hour (many results, many triggers) can't crowd out
# the agents this turn is actually about: at most MAX_PINS pins, and at least
# MIN_RANKED_SLOTS of the CAP slots always go to the ranked order.
MAX_PINS = 8
MIN_RANKED_SLOTS = 4
ARCHIVE_IDLE_DAYS = 14
# Archived agents are hidden from the working set, but one that is a strong match
# for this turn (a stage-1 BM25 score at least ARCHIVED_RECALL_MIN_SCORE and in the
# top WORKING_SET_K over all agents) is shown, marked archived, so the interaction agent isn't
# left to guess that it should call find_agents. At most ARCHIVED_RECALL_MAX.
ARCHIVED_RECALL_MAX = 2
ARCHIVED_RECALL_MIN_SCORE = 4.0

_prompt_path = Path(__file__).parent / "system_prompt.md"
SYSTEM_PROMPT = _prompt_path.read_text(encoding="utf-8").strip()


# Load and return the pre-defined system prompt from markdown file
def build_system_prompt() -> str:
    """Fixed system prompt plus the interaction agent's own core memory."""
    try:
        from ...services.conversation.core_memory import get_core_memory

        memory = get_core_memory().render()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"core memory unavailable: {exc}")
        return SYSTEM_PROMPT
    return f"{SYSTEM_PROMPT}\n\n<core_memory>\n{memory}\n</core_memory>"


# Build structured message with conversation history, active agents, and current turn
def prepare_message_with_history(
    latest_text: str,
    transcript: str,
    message_type: str = "user",
    working_set: str | None = None,
    current_turn: str | None = None,
) -> list[dict[str, str]]:
    """Compose a message that bundles history, the working set, and the latest turn.

    ``working_set``, when given, is used verbatim inside ``<working_set>``
    (the async Jev path renders it itself). ``current_turn``, when given, is the
    already-tagged blocks of a grouped turn and replaces the single tag built from
    ``latest_text`` and ``message_type``.
    """
    sections: list[str] = []

    sections.append(_render_conversation_history(transcript))
    block = working_set if working_set is not None else _current_working_set(latest_text)
    sections.append(f"<{wire.WORKING_SET}>\n{block}\n</{wire.WORKING_SET}>")
    sections.append(current_turn if current_turn is not None else _render_current_turn(latest_text, message_type))

    content = "\n\n".join(sections)
    return [{"role": "user", "content": content}]


# Format conversation transcript into XML tags for LLM context
def _render_conversation_history(transcript: str) -> str:
    history = transcript.strip()
    if not history:
        history = "None"
    return f"<conversation_history>\n{history}\n</conversation_history>"


# Render the per-turn working set: pinned agents plus the top-ranked ones
def _current_working_set(latest_text: str = "") -> str:
    active, query, now, pinned = working_set_inputs(latest_text)
    if not active:
        return "None"
    return render_working_set(active, query, now, pinned)


def working_set_inputs(latest_text: str = "") -> tuple[list[AgentRecord], str, datetime, list[str]]:
    """(active, query, now, pinned) for this turn; runs the lazy archive sweep.

    ``pinned`` is ordered by priority (see ``rank_pins``); render keeps the first
    ``MAX_PINS``.
    """
    directory = get_agent_directory()
    now = datetime.now(UTC)
    try:
        triggered = _agents_with_triggers()
    except Exception:  # pragma: no cover - defensive
        triggered = set()
    try:
        directory.archive_idle(now, idle_days=ARCHIVE_IDLE_DAYS, keep=triggered | _pending_agents())
    except Exception:  # pragma: no cover - defensive
        pass

    active = directory.all(include_archived=False)
    if not active:
        return [], "", now, []
    query, batch_texts = _turn_context(latest_text)
    pinned = rank_pins(active, _named_in(batch_texts, active), _pending_agents(), triggered)
    return active + recall_archived(directory.all(include_archived=True), active, query, now), query, now, pinned


def recall_archived(
    records: Sequence[AgentRecord], active: Sequence[AgentRecord], query: str, now: datetime
) -> list[AgentRecord]:
    """Archived agents that are strong stage-1 matches for ``query`` (see ARCHIVED_RECALL_*)."""

    archived = [r for r in records if r.status == "archived"]
    if not archived or not query.strip():
        return []
    try:
        ranked = stage1([*active, *archived], query, now, k=WORKING_SET_K)
    except Exception:  # pragma: no cover - defensive: never block a turn on recall
        return []
    return [rec for rec, score in ranked if rec.status == "archived" and score >= ARCHIVED_RECALL_MIN_SCORE][
        :ARCHIVED_RECALL_MAX
    ]


def rank_pins(
    active: Sequence[AgentRecord],
    results: Iterable[str],
    in_flight: Iterable[str],
    triggered: Iterable[str],
) -> list[str]:
    """Pinned names by priority: a result in this batch > work in flight > an
    active trigger; most recently used first within a tier. Inactive names drop."""
    recent = sorted(active, key=lambda r: (r.last_used_at, r.name), reverse=True)
    out: dict[str, None] = {}
    for tier in (set(results), set(in_flight), set(triggered)):
        for rec in recent:
            if rec.name in tier:
                out.setdefault(rec.name, None)
    return list(out)


def render_working_set(
    active: Sequence[AgentRecord],
    query: str,
    now: datetime,
    pinned: Iterable[str] = (),
    likely: str | Iterable[str] | None = None,
    p_new: float | None = None,
    ranked: Sequence[tuple[AgentRecord, float]] | None = None,
) -> str:
    """Pinned first, then top K by rank, capped; footer with the hidden count.

    ``ranked``, when given (e.g. from ``rank_agents(use_jev=True)``), replaces the
    internal stage-1 / recency order. ``likely`` is one name or several. When
    ``p_new`` is given, ``ranked`` scores are Jev probabilities, and the likely
    set and the new-agent hint are (re)derived from the gap between the top
    probabilities (``ranker.likely_matches``), merged with any ``likely`` given.
    """
    likely_set = {likely} if isinstance(likely, str) else set(likely or ())
    likely_new = False
    if p_new is not None:
        probs = {rec.name: float(score) for rec, score in (ranked or ())}
        probs[NEW] = float(p_new)
        names, likely_new = likely_matches(probs)
        likely_set.update(names)
    by_name = {r.name: r for r in active}
    # A list/tuple is taken as priority order (rank_pins); a bare set is sorted by name.
    pin_order = list(dict.fromkeys(pinned)) if isinstance(pinned, (list, tuple)) else sorted(set(pinned))
    max_pins = min(MAX_PINS, WORKING_SET_CAP - MIN_RANKED_SLOTS)
    chosen: list[AgentRecord] = [by_name[n] for n in pin_order if n in by_name][:max_pins]
    pinned_set = {r.name for r in chosen}  # pins over the limit can still earn a ranked slot
    if ranked is None:
        ranked = (
            stage1(active, query, now, k=len(active))
            if query.strip()
            else sorted(((r, 0.0) for r in active), key=lambda x: x[0].last_used_at, reverse=True)
        )
    extra = 0
    for rec, _ in ranked:
        if len(chosen) >= WORKING_SET_CAP or extra >= WORKING_SET_K:
            break
        if rec.name in by_name and rec not in chosen:
            chosen.append(rec)
            extra += 1

    lines: list[str] = []
    for rec in chosen:
        attrs = [f'name="{escape(rec.name, quote=True)}"', f'last_active="{_ago(rec.last_used_at, now)}"']
        if rec.name in pinned_set:
            attrs.append('pinned="true"')
        if rec.name in likely_set:
            attrs.append('likely_match="true"')
        if rec.status == "archived":
            attrs.append('archived="true"')
        card = escape(rec.one_line() or rec.description, quote=False)
        lines.append(f"<agent {' '.join(attrs)}>{card}</agent>" if card else f"<agent {' '.join(attrs)} />")
    if likely_new:
        lines.append(
            "<likely_new_agent>None of these agents looks like the right one; a new agent is likely needed.</likely_new_agent>"
        )
    hidden = len(active) - len(chosen)
    if hidden > 0:
        lines.append(f"<!-- {hidden} other agents not shown; use find_agents to search them (archived ones too). -->")
    return "\n".join(lines)


def _ago(when: datetime, now: datetime) -> str:
    secs = max(0, int((now - when).total_seconds()))
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def _turn_context(latest_text: str) -> tuple[str, list[str]]:
    """Query = this turn's events + last 2 user messages; batch = agent messages since our last reply."""
    from ...services.conversation import get_conversation_log

    try:
        entries = list(get_conversation_log().iter_entries())
    except Exception:  # pragma: no cover - defensive
        entries = []
    batch: list[str] = []
    for tag, _, payload in reversed(entries):
        if tag in (wire.ASSISTANT_REPLY, "wait"):
            break
        if tag == wire.EXECUTION_MESSAGE:
            batch.append(payload)
    users = [payload for tag, _, payload in entries if tag == wire.USER_MESSAGE][-2:]
    pending_users: list[str] = []
    for tag, _, payload in reversed(entries):
        if tag in (wire.ASSISTANT_REPLY, "wait"):
            break
        if tag == wire.USER_MESSAGE:
            pending_users.append(payload)
    query = " ".join([latest_text, *batch, *users, *pending_users])
    return query, [latest_text, *batch]


def _named_in(texts: Iterable[str], records: Sequence[AgentRecord]) -> set[str]:
    blob = "\n".join(t for t in texts if t)
    if not blob:
        return set()
    return {r.name for r in records if re.search(rf"\]\s*{re.escape(r.name)}:", blob)}


def _pending_agents() -> set[str]:
    try:
        from .tools import _EXECUTION_BATCH_MANAGER

        return {p["agent_name"] for p in _EXECUTION_BATCH_MANAGER.get_pending_executions()}
    except Exception:  # pragma: no cover - defensive
        return set()


def _agents_with_triggers() -> set[str]:
    """Active agents that own an active trigger: one query, not one per agent."""
    from ...services.trigger import get_trigger_service

    names = get_trigger_service().agents_with_active_triggers()
    return names & {rec.name for rec in get_agent_directory().all(include_archived=False)}


# Wrap the current message in appropriate XML tags based on sender type
def _render_current_turn(latest_text: str, message_type: str) -> str:
    tag = wire.NEW_EXECUTION_MESSAGE if message_type == wire.EXECUTION_KIND else wire.NEW_USER_MESSAGE
    body = escape(latest_text.strip(), quote=False)  # as in render_event_blocks: the text cannot close its own block
    return f"<{tag}>\n{body}\n</{tag}>"
