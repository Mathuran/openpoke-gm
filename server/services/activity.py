"""QA activity feed: one time-ordered list of what OpenPoke did, read from what it already stores.

Nothing here writes. The feed merges:

- the conversation log (``conversation/conversation.log``): user messages, replies,
  waits, and inbound events tagged with their kind (agent, trigger, watcher, heartbeat);
- every execution agent log (``execution_agents/<agent>.log``): requests, tool calls, results;
- the LLM trace (``llm_trace.jsonl``, prompts in ``llm_prompts.jsonl``);
- the mock Gmail audit (every tool call against the mock) and its wire log (mail that left);
- ``triggers.db`` (reminders the agents set).

Each log line becomes one ``Row``: ``{id, ts, turn, stream, actor, verb, object, status,
summary}``. ``stream`` is one of ``chat | agent | gmail | llm | trigger``. Lines written during a
turn carry its id (``utils.turn_context``); older lines get one by time, from the turn windows
the LLM trace defines. ``build_feed`` adds per-turn rollups (inbound kinds, LLM calls, duration,
cost) and an opaque cursor for polling; ``get_detail`` returns everything known about one row.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

from .. import wire
from ..logging_config import logger

SOURCES = ("chat", "agent", "gmail", "llm", "trigger")
DEFAULT_LIMIT = 300
MAX_LIMIT = 2_000
SUMMARY_CHARS = 240
_LOG_TS_FORMAT = "%Y-%m-%d %H:%M:%S"


class CursorError(ValueError):
    """The ``after`` cursor could not be decoded."""


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------
@dataclass
class Row:
    id: str
    ts: float  # epoch seconds shown to the client
    stream: str
    actor: str
    verb: str
    object: str = ""
    status: str = "ok"
    summary: str = ""
    turn: str | None = None
    sort: float = 0.0  # ordering key (ts, nudged within a second for coarse logs)
    detail: dict[str, Any] = field(default_factory=dict)
    # Written before turn ids existed (or by a source that cannot carry one): may get a turn by time.
    by_time: bool = False
    # Outside any turn and not part of an agent's work (the important email watcher's mailbox polls and
    # classifier calls): hidden from the feed unless asked for.
    background: bool = False
    # For an agent's tool call: the time span the call ran in (previous log line .. its own line).
    window: tuple[float, float] | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": iso(self.ts),
            "turn": self.turn,
            "stream": self.stream,
            "actor": self.actor,
            "verb": self.verb,
            "object": self.object,
            "status": self.status,
            "summary": self.summary,
            "background": self.background,
        }


@dataclass
class _Item:
    """One position in a source stream; ``row`` is None when it was folded into another row."""

    id: str
    row: Row | None


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    moment = datetime.fromtimestamp(ts, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _short(text: Any, limit: int = SUMMARY_CHARS) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _line_id(prefix: str, index: int, line_key: str) -> str:
    digest = hashlib.sha1(line_key.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:8]
    return f"{prefix}{index}-{digest}"


def _line_ts(attrs: dict[str, str], tz: tzinfo) -> float:
    """A log line's time: the precise ``at`` attribute, else its second-resolution timestamp."""

    try:
        return float(attrs["at"])
    except (KeyError, ValueError):
        return _parse_log_ts(attrs.get("timestamp", ""), tz) or 0.0


def _parse_log_ts(value: str, tz: tzinfo) -> float | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, _LOG_TS_FORMAT).replace(tzinfo=tz).timestamp()
    except ValueError:
        return None


def _parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
@dataclass
class ActivitySources:
    """Where the feed reads from. ``default_sources()`` wires the app's singletons."""

    conversation: Any  # ConversationLog-like: iter_records()
    exec_logs: Any  # ExecutionAgentLogStore-like: list_agents(), iter_records(name)
    trace_path: Path | None = None
    prompts_path: Path | None = None
    mock: Any = None  # MockGmail, when the Gmail backend is the mock
    triggers: Callable[[], list[Any]] = field(default=list)
    agent_names: Callable[[], list[str]] = field(default=list)
    tz: tzinfo = UTC


def default_sources() -> ActivitySources:
    from ..config import data_dir, get_settings
    from ..openrouter_client.metering import METER, TRACE_FILE
    from ..utils.timezones import resolve_user_timezone
    from .conversation.log import get_conversation_log
    from .execution import get_agent_directory, get_execution_agent_log_store
    from .trigger import get_trigger_service

    mock = None
    try:
        if get_settings().gmail_is_mock:
            from .mock_gmail import get_mock_gmail

            mock = get_mock_gmail()
    except Exception as exc:  # pragma: no cover - the feed works without Gmail
        logger.debug("activity: mock gmail unavailable", extra={"error": str(exc)})

    def agent_names() -> list[str]:
        names: list[str] = []
        try:
            names.extend(card.name for card in get_agent_directory().all())
        except Exception:  # pragma: no cover - defensive
            pass
        return names

    return ActivitySources(
        conversation=get_conversation_log(),
        exec_logs=get_execution_agent_log_store(),
        trace_path=METER.trace_file() or data_dir() / TRACE_FILE,
        prompts_path=METER.prompts_file(),
        mock=mock,
        triggers=get_trigger_service().list_all_triggers,
        agent_names=agent_names,
        tz=resolve_user_timezone(),
    )


class _JsonlTail:
    """Parsed lines of append-only JSONL files, read incrementally between polls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: dict[Path, tuple[int, int, list[dict[str, Any]]]] = {}

    def read(self, path: Path | None) -> list[dict[str, Any]]:
        if path is None:
            return []
        with self._lock:
            try:
                stat = path.stat()
            except FileNotFoundError:
                self._files.pop(path, None)
                return []
            inode, offset, records = self._files.get(path, (-1, 0, []))
            if inode != stat.st_ino or stat.st_size < offset:  # rotated or cleared
                offset, records = 0, []
            if stat.st_size > offset:
                with path.open("rb") as handle:
                    handle.seek(offset)
                    chunk = handle.read()
                end = chunk.rfind(b"\n")  # a line still being written waits for the next poll
                if end >= 0:
                    for raw in chunk[: end + 1].splitlines():
                        try:
                            records.append(json.loads(raw))
                        except ValueError:
                            continue
                    offset += end + 1
            self._files[path] = (stat.st_ino, offset, records)
            return list(records)


_TRACE_CACHE = _JsonlTail()


# ---------------------------------------------------------------------------
# Stream readers: each returns (stream key, items in write order)
# ---------------------------------------------------------------------------
_RESULT_LINE = re.compile(r"^\[(SUCCESS|FAILED|ERROR|TIMEOUT)\]\s*([^:\n]+):", re.MULTILINE)


def _chat_stream(sources: ActivitySources) -> list[_Item]:
    items: list[_Item] = []
    try:
        records = list(sources.conversation.iter_records())
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: conversation log unreadable", extra={"error": str(exc)})
        return items
    for index, (tag, attrs, payload) in enumerate(records):
        stamp = attrs.get("timestamp", "")
        ts = _line_ts(attrs, sources.tz)
        row_id = _line_id("c", index, f"{tag}|{stamp}|{payload[:200]}")
        turn = attrs.get("turn") or None
        detail: dict[str, Any] = {"kind": "chat", "tag": tag, "text": payload, "attributes": attrs}
        row = Row(
            id=row_id,
            ts=ts,
            sort=ts,
            stream="chat",
            actor="poke",
            verb=tag.upper(),
            summary=_short(payload),
            turn=turn,
            by_time="at" not in attrs,
            detail=detail,
        )
        if tag == wire.USER_MESSAGE:
            row.actor, row.verb = "user", "USER_MESSAGE"
            detail["inbound_kind"] = "user"
        elif tag == wire.ASSISTANT_REPLY:
            row.verb = "REPLY"
        elif tag == "wait":
            row.verb = "WAIT"
        elif tag == wire.EXECUTION_MESSAGE:
            kind = (
                attrs.get("source") or wire.EXECUTION_KIND
            )  # the line attribute is called source; old lines have none
            detail["inbound_kind"] = kind
            results = _RESULT_LINE.findall(payload)
            names = sorted({name.strip() for _, name in results})
            if results and any(status != "SUCCESS" for status, _ in results):
                row.status = "error"
            if kind == "watcher":
                row.stream, row.actor, row.verb = "gmail", "watcher", "IMPORTANT_EMAIL"
            elif kind == "heartbeat":
                row.stream, row.actor, row.verb = "trigger", "heartbeat", "HEARTBEAT"
            elif kind == "trigger":
                row.stream, row.actor, row.verb = "trigger", ", ".join(names) or "trigger", "TRIGGER_FIRED"
            else:
                row.stream, row.actor, row.verb = "agent", ", ".join(names) or kind, "RESULT"
            detail["agents"] = names
        items.append(_Item(row_id, row))
    return items


_CALLING = re.compile(r"^Calling (\S+) with: (.*)$", re.DOTALL)
# Tools also log their own calls: "<tool> succeeded | …" / "<tool> failed | …" (and the email
# search task's "search_email search | …"). Some go to the agent's own log (triggers),
# some to a log of their own named after the tool (_TOOL_LOG_SLUGS). The agent's "Calling …"
# line already records the call, so tool log lines fold into it instead of becoming rows.
_TOOL_LOG_LINE = re.compile(r"^(\w+) (succeeded|failed|search|completed)\b\s*\|?\s*(.*)$", re.DOTALL)
# ``task-email-search`` is the search tool's log from before it was renamed; old logs still show.
_TOOL_LOG_SLUGS = {"gmail-execution-agent", "search-email", "task-email-search"}
# Execution-agent tool name -> the Composio slug it calls (others: the name upper-cased).
_TOOL_SLUGS = {
    "gmail_create_draft": "GMAIL_CREATE_EMAIL_DRAFT",
    "gmail_forward_email": "GMAIL_FORWARD_MESSAGE",
    "gmail_reply_to_thread": "GMAIL_REPLY_TO_THREAD",
    "gmail_update_draft": "GMAIL_UPDATE_DRAFT",
    "gmail_delete_draft": "GMAIL_DELETE_DRAFT",
    "gmail_get_contacts": "GMAIL_GET_CONTACTS",
    "gmail_get_people": "GMAIL_GET_PEOPLE",
    "gmail_list_drafts": "GMAIL_LIST_DRAFTS",
    "gmail_search_people": "GMAIL_SEARCH_PEOPLE",
}
# Tools that run other Gmail calls inside them: every such call in their window nests under them.
_NESTED_SLUGS = {wire.SEARCH_EMAIL: {"GMAIL_FETCH_EMAILS"}}
_ARG_KEYS = (
    "subject",
    "query",
    "recipient_email",
    "to",
    "thread_id",
    "message_id",
    "draft_id",
    "label_name",
    "payload",
)


def _object_from_args(args_text: str, mock: Any = None) -> str:
    """A short object for a tool call: its subject, query, recipient or thread."""

    args: dict[str, Any] = {}
    try:
        parsed = json.loads(args_text)
        if isinstance(parsed, dict):
            args = parsed
    except ValueError:
        for key in _ARG_KEYS:  # logged args are cut at 200 chars, so JSON may be partial
            match = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)', args_text)
            if match:
                args[key] = match.group(1)
    return _object_from_dict(args, mock)


def _object_from_dict(args: dict[str, Any], mock: Any = None) -> str:
    if args.get("subject"):
        return f'"{_short(args["subject"], 80)}"'
    thread_id = args.get("thread_id")
    if thread_id and mock is not None:
        subject = _thread_subject(mock, str(thread_id))
        if subject:
            return f'"{_short(subject, 80)}"'
    for key in ("query", "recipient_email", "to", "thread_id", "message_id", "draft_id", "label_name", "payload"):
        value = args.get(key)
        if value:
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            return _short(value, 80)
    return ""


def _thread_subject(mock: Any, thread_id: str) -> str | None:
    try:
        messages = mock.thread(thread_id)
    except Exception:
        return None
    for message in messages:
        subject = getattr(message, "subject", None)
        if subject:
            return subject
    return None


def _looks_failed(response: str) -> bool:
    head = response[:300].lower()
    return head.startswith("error") or '"successful": false' in head or '"error": "' in head or "failed" in head[:60]


def _agent_stream(sources: ActivitySources, slug: str, display: str) -> list[_Item]:
    items: list[_Item] = []
    try:
        records = list(sources.exec_logs.iter_records(slug))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: agent log unreadable", extra={"agent": slug, "error": str(exc)})
        return items
    run_turn: str | None = None
    open_actions: list[Row] = []
    tool_log: list[_Item] = []  # tool log lines waiting for the agent's "Calling …" line
    prev_ts: float | None = None
    for index, (tag, attrs, payload) in enumerate(records):
        stamp = attrs.get("timestamp", "")
        ts = _line_ts(attrs, sources.tz)
        row_id = _line_id(f"a:{slug}:", index, f"{tag}|{stamp}|{payload[:200]}")
        explicit = attrs.get("turn") or None
        if tag == "agent_request":
            run_turn = explicit  # the rest of this run belongs to the dispatching turn
        turn = explicit or run_turn
        detail: dict[str, Any] = {"kind": "agent", "agent": display, "tag": tag, "attributes": attrs}
        row = Row(
            id=row_id,
            ts=ts,
            sort=ts,
            stream="agent",
            actor=display,
            verb=tag.upper(),
            turn=turn,
            by_time="at" not in attrs,
            detail=detail,
        )
        if tag == "agent_request":
            row.verb, row.summary = "REQUEST", _short(payload)
            detail["instructions"] = payload
            open_actions = []
        elif tag == "agent_action" and not _CALLING.match(payload) and _TOOL_LOG_LINE.match(payload):
            jm = _TOOL_LOG_LINE.match(payload)
            row.verb, row.summary = jm.group(1), _short(payload)
            row.status = "error" if jm.group(2) == "failed" else "ok"
            if "trigger" in jm.group(1).lower():
                row.stream = "trigger"
            detail["tool_log"] = payload
            item = _Item(row_id, row)
            tool_log.append(item)
            items.append(item)
            continue  # no window update: the tool wrote it during the call
        elif tag == "agent_action":
            match = _CALLING.match(payload)
            tool, args_text = (match.group(1), match.group(2)) if match else (payload.split(" ", 1)[0], "")
            row.verb = tool
            slack = 0.05 if "at" in attrs else 1.0
            row.window = ((prev_ts if prev_ts is not None else ts) - slack, ts + slack)
            for pending in list(tool_log):  # the tool's own log line for this call
                if pending.row is not None and pending.row.verb.lower() == tool.lower():
                    detail.setdefault("tool_log", []).append(pending.row.detail["tool_log"])
                    if pending.row.status == "error":
                        row.status = "error"
                    pending.row = None
                    tool_log.remove(pending)
            row.object = _object_from_args(args_text, sources.mock)
            row.summary = _short(f"{tool} {args_text}")
            if tool.upper().startswith("GMAIL_"):
                row.stream = "gmail"
            elif "trigger" in tool.lower():
                row.stream = "trigger"
            detail["tool"] = tool
            detail["args_logged"] = args_text
            open_actions.append(row)
        elif tag == "tool_response":
            tool, _, response = payload.partition(": ")
            for action in reversed(open_actions):
                if action.detail.get("tool") == tool and "result" not in action.detail:
                    action.detail["result"] = response
                    if _looks_failed(response):
                        action.status = "error"
                    break
            items.append(_Item(row_id, None))  # folded into its action
            prev_ts = ts
            continue
        elif tag == "agent_response":
            row.verb, row.summary = "RESPONSE", _short(payload)
            detail["response"] = payload
            if payload.startswith("Error"):
                row.status = "error"
        else:
            row.summary = _short(payload)
        items.append(_Item(row_id, row))
        prev_ts = ts
    return items


def _tool_log_stream(sources: ActivitySources, slug: str) -> list[_Item]:
    """A tool's own log (``gmail-execution-agent``, ``search_email``): rows only for
    lines no agent call claims (see ``_fold_into_actions``), and never with the log's name
    as the actor."""

    items: list[_Item] = []
    try:
        records = list(sources.exec_logs.iter_records(slug))
    except Exception:  # pragma: no cover - defensive
        return items
    for index, (tag, attrs, payload) in enumerate(records):
        stamp = attrs.get("timestamp", "")
        ts = _line_ts(attrs, sources.tz)
        row_id = _line_id(f"j:{slug}:", index, f"{tag}|{stamp}|{payload[:200]}")
        match = _TOOL_LOG_LINE.match(payload)
        tool = match.group(1) if match else payload.split(" ", 1)[0]
        args: dict[str, Any] = {}
        if match:
            args_match = re.search(r"args=(\{.*\})", match.group(3), re.DOTALL)
            if args_match:
                try:
                    args = json.loads(args_match.group(1))
                except ValueError:
                    args = {}
        row = Row(
            id=row_id,
            ts=ts,
            sort=ts,
            stream="gmail",
            actor="gmail",
            verb=tool,
            object=_object_from_dict(args, sources.mock),
            status="error" if match and match.group(2) == "failed" else "ok",
            summary=_short(payload),
            turn=attrs.get("turn") or None,
            by_time="at" not in attrs,
            detail={"kind": "tool_log", "tool_log": payload, "arguments": args},
        )
        items.append(_Item(row_id, row))
    return items


def _llm_stream(sources: ActivitySources) -> list[_Item]:
    items: list[_Item] = []
    for index, record in enumerate(_TRACE_CACHE.read(sources.trace_path)):
        call_id = str(record.get("id") or f"llm:{index}")
        ts = float(record.get("ts") or 0.0)
        tools = [c.get("name", "") for c in record.get("tool_calls") or [] if isinstance(c, dict)]
        cost = float(record.get("cost_usd") or 0.0)
        latency = float(record.get("latency") or 0.0)
        purpose = str(record.get("purpose") or "other")
        outcome = ", ".join(t for t in tools if t) or ("reply" if record.get("reply") else "no output")
        summary = (
            f"{outcome} · {record.get('prompt_tokens', 0)}→{record.get('completion_tokens', 0)} tok"
            f" · ${cost:.4f} · {latency:.1f}s"
        )
        if record.get("error"):
            summary = f"error: {_short(record['error'], 120)} · {latency:.1f}s"
        row = Row(
            id=call_id,
            ts=ts,
            sort=ts,
            stream="llm",
            actor=purpose,
            verb="LLM_CALL",
            object=str(record.get("model") or ""),
            status="error" if record.get("error") else "ok",
            summary=summary,
            turn=record.get("turn"),
            by_time="turn" not in record,
            detail={"kind": "llm", "call": record},
            # The importance classifier runs on every watcher poll, outside any turn.
            background=purpose == "classifier" and "turn" in record and not record.get("turn"),
        )
        items.append(_Item(call_id, row))
    return items


def _gmail_stream(sources: ActivitySources) -> list[_Item]:
    mock = sources.mock
    if mock is None:
        return []
    items: list[_Item] = []
    try:
        entries = list(mock.calls())
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: mock gmail audit unreadable", extra={"error": str(exc)})
        return items
    for entry in entries:
        entry_id = getattr(entry, "id", None) or f"gm:{id(entry)}"
        ts = float(getattr(entry, "wall", 0.0) or 0.0) or entry.at.timestamp()
        error = entry.error
        row = Row(
            id=entry_id,
            ts=ts,
            sort=ts,
            stream="gmail",
            actor="gmail",
            verb=entry.slug,
            object=_object_from_dict(entry.arguments or {}, mock),
            status="ok" if entry.successful else "error",
            summary=_short(error) if error else _short(json.dumps(entry.arguments, default=str), 160),
            turn=getattr(entry, "turn", None),
            detail={
                "kind": "gmail",
                "slug": entry.slug,
                "user_id": entry.user_id,
                "arguments": entry.arguments,
                "successful": entry.successful,
                "error": error,
                "warnings": list(entry.warnings),
                "data": entry.data,
                "at": entry.at.isoformat(),
            },
        )
        items.append(_Item(entry_id, row))
    return items


def _wire_stream(sources: ActivitySources) -> list[_Item]:
    mock = sources.mock
    if mock is None:
        return []
    items: list[_Item] = []
    try:
        wire = list(mock.wire)
    except Exception:  # pragma: no cover - defensive
        return items
    for record in wire:
        row_id = f"w:{record.rfc822_id}"
        ts = record.sent_at.timestamp()
        row = Row(
            id=row_id,
            ts=ts,
            sort=ts,
            stream="gmail",
            actor=record.sender,
            verb="SENT_EXTERNAL",
            by_time=True,
            object=f'"{_short(record.subject, 80)}"',
            summary=_short(f"to {', '.join(record.recipients)}"),
            detail={"kind": "wire", "record": record.model_dump(mode="json")},
        )
        items.append(_Item(row_id, row))
    return items


def _trigger_stream(sources: ActivitySources) -> list[_Item]:
    items: list[_Item] = []
    try:
        triggers = list(sources.triggers())
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: triggers unreadable", extra={"error": str(exc)})
        return items
    for trig in triggers:
        row_id = f"tr{trig.id}"
        ts = _parse_iso(trig.created_at) or 0.0
        when = trig.next_fire_at or trig.start_time or "-"
        summary = f"{trig.status} · next {when}" + (f" · {trig.recurrence_rule}" if trig.recurrence_rule else "")
        if trig.last_error:
            summary += f" · error: {trig.last_error}"
        row = Row(
            id=row_id,
            ts=ts,
            sort=ts,
            stream="trigger",
            actor=trig.agent_name,
            verb="TRIGGER_SET",
            by_time=True,
            object=_short(trig.payload, 80),
            status="error" if trig.last_error else "ok",
            summary=_short(summary),
            detail={"kind": "trigger", "trigger": trig.model_dump(mode="json")},
        )
        items.append(_Item(row_id, row))
    return items


def _slugify(name: str) -> str:
    from .execution.log_store import _slugify as slugify

    return slugify(name)


def _streams(sources: ActivitySources) -> dict[str, list[_Item]]:
    streams: dict[str, list[_Item]] = {"chat": _chat_stream(sources)}
    display: dict[str, str] = {}
    try:
        for name in sources.agent_names():
            display.setdefault(_slugify(name), name)
    except Exception:  # pragma: no cover - defensive
        pass
    try:
        slugs = list(sources.exec_logs.list_agents())
    except Exception:  # pragma: no cover - defensive
        slugs = []
    for slug in slugs:
        if slug in _TOOL_LOG_SLUGS:
            streams[f"tool_log:{slug}"] = _tool_log_stream(sources, slug)
        else:
            streams[f"agent:{slug}"] = _agent_stream(sources, slug, display.get(slug, slug))
    streams["llm"] = _llm_stream(sources)
    streams["gmail"] = _gmail_stream(sources)
    streams["wire"] = _wire_stream(sources)
    streams["trigger"] = _trigger_stream(sources)
    _fold_into_actions(streams)
    _attach_turns(streams)
    return streams


def _fits(row: Row, action: Row, start: float, end: float, taken: set[str]) -> bool:
    """Whether *row* happened inside the agent tool call *action* and is not already attached to another."""

    if row.id in taken or not start <= row.ts <= end:
        return False
    if action.turn and not row.by_time:
        # Calls inside an agent's tool call carry its turn (the context is copied into the
        # agent's task); a watcher poll in the same instant has none.
        return row.turn == action.turn
    return not (action.turn and row.turn and row.turn != action.turn)


def _fold_into_actions(streams: dict[str, list[_Item]]) -> None:
    """Gmail calls made inside an agent's tool call become part of that call's row.

    For each ``Calling <tool>`` row, the mock audit entries and tool log lines that ran
    in its window (since the agent's previous log line), in the same turn, for the slug the
    tool calls (case-insensitive), attach to it: one for a direct Gmail tool, all of them for
    a tool that nests calls (``search_email``). The row keeps the agent as actor; its
    status comes from the audit. Folded items stay in their streams (for the cursor) but emit
    nothing. Audit entries no agent call claims, outside any turn, are the importance
    watcher's mailbox polls: ``background``.
    """

    audit = [item.row for item in streams.get("gmail", []) if item.row is not None]
    tool_log = [
        item.row
        for key, items in streams.items()
        if key.startswith("tool_log:")
        for item in items
        if item.row is not None
    ]
    owners: dict[str, Row] = {row.id: row for row in audit}  # audit id -> the row that shows it
    taken: set[str] = set()
    actions = sorted(
        (
            item.row
            for key, items in streams.items()
            if key.startswith("agent:")
            for item in items
            if item.row is not None and item.row.window is not None
        ),
        key=lambda r: r.sort,
    )
    for action in actions:
        written = str(action.detail.get("tool") or action.verb)  # as the log spells it: logs outlive renames
        tool = wire.canonical_tool_name(written)
        nested = _NESTED_SLUGS.get(tool.lower())
        slug = _TOOL_SLUGS.get(tool.lower(), tool.upper())
        wanted = nested or {slug}
        start, end = action.window or (action.ts, action.ts)

        calls = [r for r in audit if _fits(r, action, start, end, taken) and r.verb.upper() in wanted]
        lines = [
            r
            for r in tool_log
            if _fits(r, action, start, end, taken)
            and r.verb.lower() in ({tool.lower(), written.lower()} | {w.lower() for w in wanted})
        ]
        if not nested:  # one Gmail call per direct tool call: the latest before the log line
            calls, lines = calls[-1:], lines[-1:]
        if not calls and not lines:
            continue
        for row in calls + lines:
            taken.add(row.id)
            owners[row.id] = action
        if lines:
            action.detail.setdefault("tool_log", [])
            if isinstance(action.detail["tool_log"], str):
                action.detail["tool_log"] = [action.detail["tool_log"]]
            action.detail["tool_log"].extend(r.detail["tool_log"] for r in lines)
        if calls:
            children = [{**r.detail, "audit_id": r.id, "ts": iso(r.ts)} for r in calls]
            action.detail["gmail_calls"] = children
            if not nested:
                action.detail["gmail"] = children[0]
            action.status = "ok" if all(r.status == "ok" for r in calls) else "error"
            action.object = calls[0].object or action.object
            action.ts = action.sort = calls[0].ts  # when the Gmail call ran (the log line comes after)
            if not action.turn:
                action.turn = next((r.turn for r in calls if r.turn), None)
        elif any(r.status == "error" for r in lines):
            action.status = "error"
        action.stream = "gmail"
        if not nested and slug.startswith("GMAIL_"):
            action.verb = slug  # one spelling for a Gmail call, whoever made it
        if nested:
            action.summary = _short(f"{len(calls)} Gmail call(s) · {action.summary}")
    for key, items in streams.items():
        if key == "gmail" or key.startswith("tool_log:"):
            for item in items:
                if item.row is not None and item.row.id in taken:
                    item.row = None
    for row in audit:
        if row.id not in taken and not row.turn:
            row.background = True
    _link_wire(streams, audit, owners)


_SEND_SLUGS = {"GMAIL_REPLY_TO_THREAD", "GMAIL_SEND_DRAFT", "GMAIL_SEND_EMAIL", "GMAIL_FORWARD_MESSAGE"}


def _link_wire(streams: dict[str, list[_Item]], audit: list[Row], owners: dict[str, Row]) -> None:
    """Mail that left the mock takes the turn (and agent) of the send call that caused it.

    Both carry the mock's clock: the wire record's ``sent_at`` is stamped during the call.
    """

    sends = [(_parse_iso(row.detail.get("at")), row) for row in audit if row.verb in _SEND_SLUGS]
    for item in streams.get("wire", []):
        wire = item.row
        if wire is None:
            continue
        sent_at = wire.ts
        best: Row | None = None
        best_gap = 2.0
        for at, row in sends:
            if at is None:
                continue
            gap = abs(sent_at - at)
            if gap <= best_gap:
                best, best_gap = row, gap
        if best is None:
            continue
        owner = owners.get(best.id, best)
        wire.detail["caused_by"] = owner.id
        if owner.turn:
            wire.turn = owner.turn
        if owner.detail.get("kind") == "agent":
            wire.detail["sender"] = wire.actor
            wire.actor = owner.actor


def _attach_turns(streams: dict[str, list[_Item]]) -> None:
    """Give rows that could not record a turn id the turn whose time window holds them.

    Only rows marked ``by_time``: lines from before turn ids existed, mail that left the
    mock without a matching send, and triggers. A new log line without a turn really ran
    outside any turn (the important email watcher, startup) and keeps ``turn: null``.
    """

    windows: dict[str, list[float]] = {}
    for items in streams.values():
        for item in items:
            row = item.row
            if row is None or not row.turn or not row.ts:
                continue
            end = row.ts
            if row.stream == "llm":
                end += float(row.detail["call"].get("latency") or 0.0)
            span = windows.setdefault(row.turn, [row.ts, end])
            span[0] = min(span[0], row.ts)
            span[1] = max(span[1], end)
    if not windows:
        return
    ordered = sorted(windows.items(), key=lambda kv: kv[1][0])
    for items in streams.values():
        for item in items:
            row = item.row
            if row is None or row.turn or not row.ts or not row.by_time:
                continue
            best: str | None = None
            for turn, (start, end) in ordered:
                if start <= row.ts + 1.0 and row.ts <= end + 1.0:
                    best = turn  # latest-starting window that holds the row wins
            row.turn = best


# ---------------------------------------------------------------------------
# Cursor
# ---------------------------------------------------------------------------
def encode_cursor(positions: dict[str, tuple[int, str | None]]) -> str:
    raw = json.dumps({k: [n, last] for k, (n, last) in positions.items()}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict[str, tuple[int, str | None]]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        return {str(k): (int(v[0]), v[1]) for k, v in data.items()}
    except (ValueError, TypeError, KeyError, IndexError, binascii.Error) as exc:
        raise CursorError("invalid cursor") from exc


def _end_position(items: list[_Item]) -> tuple[int, str | None]:
    return (len(items), items[-1].id if items else None)


def _new_since(items: list[_Item], position: tuple[int, str | None] | None) -> int:
    """Index of the first item the cursor has not seen."""

    if position is None:
        return 0
    count, last = position
    if last is None:
        return 0
    if 0 < count <= len(items) and items[count - 1].id == last:
        return count
    for index in range(len(items) - 1, -1, -1):  # the stream shifted (cap) or was rewritten
        if items[index].id == last:
            return index + 1
    return 0  # cleared or rotated: everything is new


# ---------------------------------------------------------------------------
# Feed
# ---------------------------------------------------------------------------
def _rollups(rows: Iterable[Row]) -> dict[str, dict[str, Any]]:
    turns: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not row.turn:
            continue
        t = turns.setdefault(
            row.turn,
            {
                "turn": row.turn,
                "started": None,
                "ended": None,
                "duration_s": 0.0,
                "kinds": set(),
                "llm_calls": 0,
                "cost_usd": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "errors": 0,
                "agents": set(),
                "rows": 0,
            },
        )
        t["rows"] += 1
        end = row.ts
        if row.stream == "llm":
            call = row.detail.get("call", {})
            end += float(call.get("latency") or 0.0)
            t["llm_calls"] += 1
            t["cost_usd"] += float(call.get("cost_usd") or 0.0)
            t["prompt_tokens"] += int(call.get("prompt_tokens") or 0)
            t["completion_tokens"] += int(call.get("completion_tokens") or 0)
        if row.detail.get("kind") == "chat" and row.detail.get("tag") in (wire.USER_MESSAGE, wire.EXECUTION_MESSAGE):
            t["kinds"].add(row.detail.get("inbound_kind") or wire.EXECUTION_KIND)
        if row.detail.get("kind") == "agent":
            t["agents"].add(row.actor)
        if row.status == "error":
            t["errors"] += 1
        if row.ts:
            t["started"] = row.ts if t["started"] is None else min(t["started"], row.ts)
            t["ended"] = end if t["ended"] is None else max(t["ended"], end)
    for t in turns.values():
        t["duration_s"] = round((t["ended"] or 0) - (t["started"] or 0), 3) if t["started"] else 0.0
        t["started"], t["ended"] = iso(t["started"]), iso(t["ended"])
        t["kinds"] = sorted(t["kinds"])
        t["agents"] = sorted(t["agents"])
        t["cost_usd"] = round(t["cost_usd"], 6)
    return turns


def _ordered(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: (r.sort, r.id))


def build_feed(
    sources: ActivitySources | None = None,
    *,
    after: str | None = None,
    limit: int = DEFAULT_LIMIT,
    background: bool = False,
) -> dict[str, Any]:
    """Rows (oldest first), turn rollups for the turns those rows touch, and the next cursor.

    ``background`` rows (the important email watcher's mailbox polls and classifier calls, outside
    any turn and any agent's work) are left out unless ``background`` is true; the response
    counts them in ``background`` either way.

    Without ``after``: the latest ``limit`` rows (``has_more`` says older ones exist). With
    ``after``: rows written since that cursor, oldest first, at most ``limit`` (``has_more``
    says poll again at once). Rows are unique by ``id``; a client should upsert by id, since
    a capped page can repeat a few rows on the next poll, and a turn's rollup grows while
    the turn runs.
    """

    sources = sources or default_sources()
    limit = max(1, min(int(limit), MAX_LIMIT))
    streams = _streams(sources)
    all_rows = [item.row for items in streams.values() for item in items if item.row is not None]
    rollups = _rollups(all_rows)
    end = {key: _end_position(items) for key, items in streams.items()}
    hidden = [r for r in all_rows if r.background]

    def shown(row: Row | None) -> bool:
        return row is not None and (background or not row.background)

    if after is None:
        ordered = _ordered(r for r in all_rows if shown(r))
        rows = ordered[-limit:]
        cursor, has_more = end, len(ordered) > limit
    else:
        seen = decode_cursor(after)
        fresh: list[tuple[str, int, _Item]] = []
        for key, items in streams.items():
            start = _new_since(items, seen.get(key))
            fresh.extend((key, index, items[index]) for index in range(start, len(items)))
        ordered_fresh = sorted((f for f in fresh if shown(f[2].row)), key=lambda f: (f[2].row.sort, f[2].row.id))
        has_more = len(ordered_fresh) > limit
        page = ordered_fresh[:limit]
        rows = [f[2].row for f in page]
        if not has_more:
            cursor = end
        else:
            # Per stream, advance only through the items this page covered, so nothing is skipped.
            returned = {f[2].id for f in page}
            cursor = {}
            for key, items in streams.items():
                index = _new_since(items, seen.get(key))
                while index < len(items) and (not shown(items[index].row) or items[index].id in returned):
                    index += 1
                cursor[key] = (index, items[index - 1].id if index else None)

    touched = {r.turn for r in rows if r.turn}
    turns = sorted((rollups[t] for t in touched), key=lambda t: t["started"] or "")
    return {
        "rows": [r.public() for r in rows],
        "turns": turns,
        "cursor": encode_cursor(cursor),
        "has_more": has_more,
        "background": {
            "shown": background,
            "rows": len(hidden),
            "gmail_calls": sum(r.stream == "gmail" for r in hidden),
            "llm_calls": sum(r.stream == "llm" for r in hidden),
            "cost_usd": round(
                sum(float(r.detail.get("call", {}).get("cost_usd") or 0.0) for r in hidden if r.stream == "llm"), 6
            ),
        },
    }


def _find_prompt(path: Path | None, call_id: str) -> dict[str, Any] | None:
    if path is None:
        return None
    needle = f'"id": "{call_id}"'
    for candidate in (path, path.with_name(path.name + ".1")):
        try:
            with candidate.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if needle in line:
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue
                        if record.get("id") == call_id:
                            return record
        except FileNotFoundError:
            continue
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("activity: prompt lookup failed", extra={"error": str(exc)})
    return None


def get_detail(row_id: str, sources: ActivitySources | None = None) -> dict[str, Any] | None:
    """Everything known about one row, or None. LLM rows include the request prompt."""

    sources = sources or default_sources()
    streams = _streams(sources)
    for items in streams.values():
        for item in items:
            row = item.row
            if row is None or row.id != row_id:
                continue
            detail = dict(row.detail)
            if row.stream == "llm":
                detail["prompt"] = _find_prompt(sources.prompts_path, row.id)
            rollup = (
                _rollups(
                    r.row for its in streams.values() for r in its if r.row is not None and r.row.turn == row.turn
                ).get(row.turn)
                if row.turn
                else None
            )
            return {"row": row.public(), "detail": _jsonable(detail), "turn": rollup}
    return None


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:  # pragma: no cover - defensive
        return str(value)


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "SOURCES",
    "ActivitySources",
    "CursorError",
    "Row",
    "build_feed",
    "decode_cursor",
    "default_sources",
    "encode_cursor",
    "get_detail",
]
