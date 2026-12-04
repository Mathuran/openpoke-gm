"""QA activity feed: one time-ordered list of what OpenPoke did, read from what it already stores.

Nothing here writes. The feed merges:

- the conversation log (``conversation/poke_conversation.log``): user messages, replies,
  waits, and inbound events tagged with their ``source`` (agent, trigger, watcher, heartbeat);
- every execution agent log (``execution_agents/<agent>.log``): requests, tool calls, results;
- the LLM trace (``llm_trace.jsonl``, prompts in ``llm_prompts.jsonl``);
- the mock Gmail audit (every tool call against the mock) and its wire log (mail that left);
- ``triggers.db`` (reminders the agents set).

Each source line becomes one ``Row``: ``{id, ts, turn, source, actor, verb, object, status,
summary}``. ``source`` is one of ``chat | agent | gmail | llm | trigger``. Lines written during a
turn carry its id (``utils.turn_context``); older lines get one by time, from the turn windows
the LLM trace defines. ``build_feed`` adds per-turn rollups (wake sources, LLM calls, duration,
cost) and an opaque cursor for polling; ``get_detail`` returns everything known about one row.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..logging_config import logger

UTC = timezone.utc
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
    source: str
    actor: str
    verb: str
    object: str = ""
    status: str = "ok"
    summary: str = ""
    turn: Optional[str] = None
    sort: float = 0.0  # ordering key (ts, nudged within a second for coarse logs)
    detail: Dict[str, Any] = field(default_factory=dict)
    # Written before turn ids existed (or by a source that cannot carry one): may get a turn by time.
    by_time: bool = False

    def public(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "ts": iso(self.ts),
            "turn": self.turn,
            "source": self.source,
            "actor": self.actor,
            "verb": self.verb,
            "object": self.object,
            "status": self.status,
            "summary": self.summary,
        }


@dataclass
class _Item:
    """One position in a source stream; ``row`` is None when it was folded into another row."""

    id: str
    row: Optional[Row]


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    moment = datetime.fromtimestamp(ts, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _short(text: Any, limit: int = SUMMARY_CHARS) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _line_id(prefix: str, index: int, line_key: str) -> str:
    digest = hashlib.sha1(line_key.encode("utf-8", "replace")).hexdigest()[:8]
    return f"{prefix}{index}-{digest}"


def _line_ts(attrs: Dict[str, str], tz: tzinfo) -> float:
    """A log line's time: the precise ``at`` attribute, else its second-resolution timestamp."""

    try:
        return float(attrs["at"])
    except (KeyError, ValueError):
        return _parse_log_ts(attrs.get("timestamp", ""), tz) or 0.0


def _parse_log_ts(value: str, tz: tzinfo) -> Optional[float]:
    if not value:
        return None
    try:
        return datetime.strptime(value, _LOG_TS_FORMAT).replace(tzinfo=tz).timestamp()
    except ValueError:
        return None


def _parse_iso(value: Optional[str]) -> Optional[float]:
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
    trace_path: Optional[Path] = None
    prompts_path: Optional[Path] = None
    mock: Any = None  # MockGmail, when the Gmail backend is the mock
    triggers: Callable[[], List[Any]] = field(default=lambda: [])
    agent_names: Callable[[], List[str]] = field(default=lambda: [])
    tz: tzinfo = UTC


def default_sources() -> ActivitySources:
    from ..config import data_dir, get_settings
    from ..openrouter_client.metering import METER, TRACE_FILE
    from ..utils.timezones import resolve_user_timezone
    from .conversation.log import get_conversation_log
    from .execution import get_agent_directory, get_agent_roster, get_execution_agent_logs
    from .triggers import get_trigger_service

    mock = None
    try:
        if get_settings().gmail_is_mock:
            from .mocked_gmail import get_mock_gmail

            mock = get_mock_gmail()
    except Exception as exc:  # pragma: no cover - the feed works without Gmail
        logger.debug("activity: mock gmail unavailable", extra={"error": str(exc)})

    def agent_names() -> List[str]:
        names: List[str] = []
        try:
            names.extend(card.name for card in get_agent_directory().all())
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            names.extend(get_agent_roster().get_agents())
        except Exception:  # pragma: no cover - defensive
            pass
        return names

    return ActivitySources(
        conversation=get_conversation_log(),
        exec_logs=get_execution_agent_logs(),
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
        self._files: Dict[Path, Tuple[int, int, List[Dict[str, Any]]]] = {}

    def read(self, path: Optional[Path]) -> List[Dict[str, Any]]:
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


def _chat_stream(sources: ActivitySources) -> List[_Item]:
    items: List[_Item] = []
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
        detail: Dict[str, Any] = {"kind": "chat", "tag": tag, "text": payload, "attributes": attrs}
        row = Row(id=row_id, ts=ts, sort=ts, source="chat",
                  actor="poke", verb=tag.upper(), summary=_short(payload), turn=turn,
                  by_time="at" not in attrs, detail=detail)
        if tag == "user_message":
            row.actor, row.verb = "user", "USER_MESSAGE"
            detail["wake"] = "user"
        elif tag == "poke_reply":
            row.verb = "REPLY"
        elif tag == "wait":
            row.verb = "WAIT"
        elif tag == "agent_message":
            wake = attrs.get("source") or "agent"  # lines from before the source tag
            detail["wake"] = wake
            results = _RESULT_LINE.findall(payload)
            names = sorted({name.strip() for _, name in results})
            if results and any(status != "SUCCESS" for status, _ in results):
                row.status = "error"
            if wake == "watcher":
                row.source, row.actor, row.verb = "gmail", "watcher", "IMPORTANT_EMAIL"
            elif wake == "heartbeat":
                row.source, row.actor, row.verb = "trigger", "heartbeat", "HEARTBEAT"
            elif wake == "trigger":
                row.source, row.actor, row.verb = "trigger", ", ".join(names) or "trigger", "TRIGGER_FIRED"
            else:
                row.source, row.actor, row.verb = "agent", ", ".join(names) or wake, "RESULT"
            detail["agents"] = names
        items.append(_Item(row_id, row))
    return items


_CALLING = re.compile(r"^Calling (\S+) with: (.*)$", re.DOTALL)
_ARG_KEYS = ("subject", "query", "recipient_email", "to", "thread_id", "message_id", "draft_id", "label_name", "payload")


def _object_from_args(args_text: str, mock: Any = None) -> str:
    """A short object for a tool call: its subject, query, recipient or thread."""

    args: Dict[str, Any] = {}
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


def _object_from_dict(args: Dict[str, Any], mock: Any = None) -> str:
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


def _thread_subject(mock: Any, thread_id: str) -> Optional[str]:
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
    return (
        head.startswith("error")
        or '"successful": false' in head
        or '"error": "' in head
        or "failed" in head[:60]
    )


def _agent_stream(sources: ActivitySources, slug: str, display: str) -> List[_Item]:
    items: List[_Item] = []
    try:
        records = list(sources.exec_logs.iter_records(slug))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: agent log unreadable", extra={"agent": slug, "error": str(exc)})
        return items
    run_turn: Optional[str] = None
    open_actions: List[Row] = []
    for index, (tag, attrs, payload) in enumerate(records):
        stamp = attrs.get("timestamp", "")
        ts = _line_ts(attrs, sources.tz)
        row_id = _line_id(f"a:{slug}:", index, f"{tag}|{stamp}|{payload[:200]}")
        explicit = attrs.get("turn") or None
        if tag == "agent_request":
            run_turn = explicit  # the rest of this run belongs to the dispatching turn
        turn = explicit or run_turn
        detail: Dict[str, Any] = {"kind": "agent", "agent": display, "tag": tag, "attributes": attrs}
        row = Row(id=row_id, ts=ts, sort=ts, source="agent", actor=display,
                  verb=tag.upper(), turn=turn, by_time="at" not in attrs, detail=detail)
        if tag == "agent_request":
            row.verb, row.summary = "REQUEST", _short(payload)
            detail["instructions"] = payload
            open_actions = []
        elif tag == "agent_action":
            match = _CALLING.match(payload)
            tool, args_text = (match.group(1), match.group(2)) if match else (payload.split(" ", 1)[0], "")
            row.verb = tool
            row.object = _object_from_args(args_text, sources.mock)
            row.summary = _short(f"{tool} {args_text}")
            if tool.upper().startswith("GMAIL_"):
                row.source = "gmail"
            elif "trigger" in tool.lower():
                row.source = "trigger"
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
            continue
        elif tag == "agent_response":
            row.verb, row.summary = "RESPONSE", _short(payload)
            detail["response"] = payload
            if payload.startswith("Error"):
                row.status = "error"
        else:
            row.summary = _short(payload)
        items.append(_Item(row_id, row))
    return items


def _llm_stream(sources: ActivitySources) -> List[_Item]:
    items: List[_Item] = []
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
            id=call_id, ts=ts, sort=ts, source="llm", actor=purpose, verb="LLM_CALL",
            object=str(record.get("model") or ""), status="error" if record.get("error") else "ok",
            summary=summary, turn=record.get("turn"), by_time="turn" not in record,
            detail={"kind": "llm", "call": record},
        )
        items.append(_Item(call_id, row))
    return items


def _gmail_stream(sources: ActivitySources) -> List[_Item]:
    mock = sources.mock
    if mock is None:
        return []
    items: List[_Item] = []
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
            id=entry_id, ts=ts, sort=ts, source="gmail", actor="gmail", verb=entry.slug,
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


def _wire_stream(sources: ActivitySources) -> List[_Item]:
    mock = sources.mock
    if mock is None:
        return []
    items: List[_Item] = []
    try:
        wire = list(mock.wire)
    except Exception:  # pragma: no cover - defensive
        return items
    for record in wire:
        row_id = f"w:{record.rfc822_id}"
        ts = record.sent_at.timestamp()
        row = Row(
            id=row_id, ts=ts, sort=ts, source="gmail", actor=record.sender, verb="SENT_EXTERNAL", by_time=True,
            object=f'"{_short(record.subject, 80)}"', summary=_short(f"to {', '.join(record.recipients)}"),
            detail={"kind": "wire", "record": record.model_dump(mode="json")},
        )
        items.append(_Item(row_id, row))
    return items


def _trigger_stream(sources: ActivitySources) -> List[_Item]:
    items: List[_Item] = []
    try:
        triggers = list(sources.triggers())
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("activity: triggers unreadable", extra={"error": str(exc)})
        return items
    for trig in triggers:
        row_id = f"tr{trig.id}"
        ts = _parse_iso(trig.created_at) or 0.0
        when = trig.next_trigger or trig.start_time or "-"
        summary = f"{trig.status} · next {when}" + (f" · {trig.recurrence_rule}" if trig.recurrence_rule else "")
        if trig.last_error:
            summary += f" · error: {trig.last_error}"
        row = Row(
            id=row_id, ts=ts, sort=ts, source="trigger", actor=trig.agent_name, verb="TRIGGER_SET", by_time=True,
            object=_short(trig.payload, 80), status="error" if trig.last_error else "ok", summary=_short(summary),
            detail={"kind": "trigger", "trigger": trig.model_dump(mode="json")},
        )
        items.append(_Item(row_id, row))
    return items


def _slugify(name: str) -> str:
    from .execution.log_store import _slugify as slugify

    return slugify(name)


def _streams(sources: ActivitySources) -> Dict[str, List[_Item]]:
    streams: Dict[str, List[_Item]] = {"chat": _chat_stream(sources)}
    display: Dict[str, str] = {}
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
        streams[f"agent:{slug}"] = _agent_stream(sources, slug, display.get(slug, slug))
    streams["llm"] = _llm_stream(sources)
    streams["gmail"] = _gmail_stream(sources)
    streams["wire"] = _wire_stream(sources)
    streams["trigger"] = _trigger_stream(sources)
    _fold_gmail_into_actions(streams)
    _attach_turns(streams)
    return streams


def _fold_gmail_into_actions(streams: Dict[str, List[_Item]]) -> None:
    """An agent's Gmail tool call and the mock's audit entry for it become one row.

    The agent row keeps the agent as actor and gains the full arguments and the result;
    the audit item stays in its stream (for the cursor) but emits nothing. Matching is by
    tool slug and time: the log line is written, to the second, just after the call.
    """

    audit = [item.row for item in streams.get("gmail", []) if item.row is not None]
    if not audit:
        return
    owners: Dict[str, Row] = {row.id: row for row in audit}  # audit id -> the row that shows it
    taken: set[str] = set()
    for key, items in streams.items():
        if not key.startswith("agent:"):
            continue
        for item in items:
            row = item.row
            if row is None or not row.verb.upper().startswith("GMAIL_"):
                continue
            logged = row.ts  # written just after the call (or, on old lines, the second it fell in)
            best: Optional[Row] = None
            for entry in audit:
                if entry.id in taken or entry.verb != row.verb:
                    continue
                if logged - 1.0 <= entry.ts <= logged + 1.0 and (best is None or entry.ts > best.ts):
                    best = entry
            if best is None:
                continue
            taken.add(best.id)
            owners[best.id] = row
            row.source = "gmail"
            row.status = best.status
            row.object = best.object or row.object
            row.detail["gmail"] = {**best.detail, "audit_id": best.id}
            row.ts = best.ts  # the audit's clock is exact
            row.sort = best.sort
            if not row.turn and best.turn:
                row.turn = best.turn
    for item in streams.get("gmail", []):
        if item.row is not None and item.row.id in taken:
            item.row = None
    _link_wire(streams, audit, owners)


_SEND_SLUGS = {"GMAIL_REPLY_TO_THREAD", "GMAIL_SEND_DRAFT", "GMAIL_SEND_EMAIL", "GMAIL_FORWARD_MESSAGE"}


def _link_wire(streams: Dict[str, List[_Item]], audit: List[Row], owners: Dict[str, Row]) -> None:
    """Mail that left the mock takes the turn (and agent) of the send call that caused it.

    Both carry the mock's clock: the wire record's ``sent_at`` is stamped during the call.
    """

    sends = [(_parse_iso(row.detail.get("at")), row) for row in audit if row.verb in _SEND_SLUGS]
    for item in streams.get("wire", []):
        wire = item.row
        if wire is None:
            continue
        sent_at = wire.ts
        best: Optional[Row] = None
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


def _attach_turns(streams: Dict[str, List[_Item]]) -> None:
    """Give rows that could not record a turn id the turn whose time window holds them.

    Only rows marked ``by_time``: lines from before turn ids existed, mail that left the
    mock without a matching send, and triggers. A new log line without a turn really ran
    outside any turn (the importance watcher, startup) and keeps ``turn: null``.
    """

    windows: Dict[str, List[float]] = {}
    for items in streams.values():
        for item in items:
            row = item.row
            if row is None or not row.turn or not row.ts:
                continue
            end = row.ts
            if row.source == "llm":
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
            best: Optional[str] = None
            for turn, (start, end) in ordered:
                if start <= row.ts + 1.0 and row.ts <= end + 1.0:
                    best = turn  # latest-starting window that holds the row wins
            row.turn = best


# ---------------------------------------------------------------------------
# Cursor
# ---------------------------------------------------------------------------
def encode_cursor(positions: Dict[str, Tuple[int, Optional[str]]]) -> str:
    raw = json.dumps({k: [n, last] for k, (n, last) in positions.items()}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> Dict[str, Tuple[int, Optional[str]]]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        return {str(k): (int(v[0]), v[1]) for k, v in data.items()}
    except (ValueError, TypeError, KeyError, IndexError, binascii.Error) as exc:
        raise CursorError("invalid cursor") from exc


def _end_position(items: List[_Item]) -> Tuple[int, Optional[str]]:
    return (len(items), items[-1].id if items else None)


def _new_since(items: List[_Item], position: Optional[Tuple[int, Optional[str]]]) -> int:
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
def _rollups(rows: Iterable[Row]) -> Dict[str, Dict[str, Any]]:
    turns: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if not row.turn:
            continue
        t = turns.setdefault(row.turn, {
            "turn": row.turn, "started": None, "ended": None, "duration_s": 0.0, "wake": set(),
            "llm_calls": 0, "cost_usd": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
            "errors": 0, "agents": set(), "rows": 0,
        })
        t["rows"] += 1
        end = row.ts
        if row.source == "llm":
            call = row.detail.get("call", {})
            end += float(call.get("latency") or 0.0)
            t["llm_calls"] += 1
            t["cost_usd"] += float(call.get("cost_usd") or 0.0)
            t["prompt_tokens"] += int(call.get("prompt_tokens") or 0)
            t["completion_tokens"] += int(call.get("completion_tokens") or 0)
        if row.detail.get("kind") == "chat" and row.detail.get("tag") in ("user_message", "agent_message"):
            t["wake"].add(row.detail.get("wake") or "agent")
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
        t["wake"] = sorted(t["wake"])
        t["agents"] = sorted(t["agents"])
        t["cost_usd"] = round(t["cost_usd"], 6)
    return turns


def _ordered(rows: Iterable[Row]) -> List[Row]:
    return sorted(rows, key=lambda r: (r.sort, r.id))


def build_feed(
    sources: Optional[ActivitySources] = None,
    *,
    after: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
) -> Dict[str, Any]:
    """Rows (oldest first), turn rollups for the turns those rows touch, and the next cursor.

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

    if after is None:
        ordered = _ordered(all_rows)
        rows = ordered[-limit:]
        cursor, has_more = end, len(ordered) > limit
    else:
        seen = decode_cursor(after)
        fresh: List[Tuple[str, int, _Item]] = []
        for key, items in streams.items():
            start = _new_since(items, seen.get(key))
            fresh.extend((key, index, items[index]) for index in range(start, len(items)))
        ordered_fresh = sorted(
            (f for f in fresh if f[2].row is not None), key=lambda f: (f[2].row.sort, f[2].row.id)
        )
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
                while index < len(items) and (items[index].row is None or items[index].id in returned):
                    index += 1
                cursor[key] = (index, items[index - 1].id if index else None)

    touched = {r.turn for r in rows if r.turn}
    turns = sorted((rollups[t] for t in touched), key=lambda t: t["started"] or "")
    return {
        "rows": [r.public() for r in rows],
        "turns": turns,
        "cursor": encode_cursor(cursor),
        "has_more": has_more,
    }


def _find_prompt(path: Optional[Path], call_id: str) -> Optional[Dict[str, Any]]:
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


def get_detail(row_id: str, sources: Optional[ActivitySources] = None) -> Optional[Dict[str, Any]]:
    """Everything known about one row, or None. LLM rows include the request prompt."""

    sources = sources or default_sources()
    streams = _streams(sources)
    for items in streams.values():
        for item in items:
            row = item.row
            if row is None or row.id != row_id:
                continue
            detail = dict(row.detail)
            if row.source == "llm":
                detail["prompt"] = _find_prompt(sources.prompts_path, row.id)
            rollup = _rollups(
                r.row for its in streams.values() for r in its if r.row is not None and r.row.turn == row.turn
            ).get(row.turn) if row.turn else None
            return {"row": row.public(), "detail": _jsonable(detail), "turn": rollup}
    return None


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:  # pragma: no cover - defensive
        return str(value)


__all__ = [
    "ActivitySources",
    "CursorError",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "Row",
    "SOURCES",
    "build_feed",
    "decode_cursor",
    "default_sources",
    "encode_cursor",
    "get_detail",
]
