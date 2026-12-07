from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from html import escape, unescape
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ... import wire
from ...config import data_dir, get_settings
from ...logging_config import logger
from ...migrations import data_file
from ...schemas import ChatMessage
from ...utils.log_lines import split_log_lines
from ...utils.timezones import now_in_user_timezone
from ...utils.turn_context import current_turn

if TYPE_CHECKING:  # pragma: no cover - used for type checkers only
    from .summarization import WorkingMemoryLog


_DATA_DIR = data_dir()
_CONVERSATION_LOG_PATH = data_file(_DATA_DIR, "conversation/conversation.log")


class TranscriptFormatter(Protocol):
    def __call__(self, tag: str, timestamp: str, payload: str) -> str:  # pragma: no cover - typing protocol
        ...


def _encode_payload(payload: str) -> str:
    normalized = payload.replace("\r\n", "\n").replace("\r", "\n")
    collapsed = normalized.replace("\n", "\\n")
    return escape(collapsed, quote=False)


def _decode_payload(payload: str) -> str:
    return unescape(payload).replace("\\n", "\n")


def _default_formatter(tag: str, timestamp: str, payload: str, attrs: dict[str, str] | None = None) -> str:
    encoded = _encode_payload(payload)
    # Extra attributes (source, turn) go before the timestamp; readers that only
    # know about ``timestamp`` still parse the line.
    extra = "".join(f' {key}="{escape(str(value), quote=True)}"' for key, value in (attrs or {}).items())
    return f'<{tag}{extra} timestamp="{timestamp}">{encoded}</{tag}>\n'


def _resolve_working_memory_log() -> WorkingMemoryLog:
    from .summarization import get_working_memory_log

    return get_working_memory_log()


_ATTR_PATTERN = re.compile(r"(\w+)\s*=\s*\"([^\"]*)\"")


class ConversationLog:
    """Append-only conversation log persisted to disk for the interaction agent."""

    def __init__(self, path: Path, formatter: TranscriptFormatter = _default_formatter):
        self._path = path
        self._formatter = formatter
        self._lock = threading.Lock()
        self._ensure_directory()
        self._working_memory_log = _resolve_working_memory_log()

    def _ensure_directory(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("conversation log directory creation failed", extra={"error": str(exc)})

    def _append(self, tag: str, payload: str, **attrs: str | None) -> str:
        timestamp = now_in_user_timezone("%Y-%m-%d %H:%M:%S")
        attributes = {key: str(value) for key, value in attrs.items() if value}
        turn = current_turn()
        if turn:
            attributes["turn"] = turn
        # Sub-second wall clock, so the activity feed can order lines against
        # LLM calls and tool calls; the transcript never renders it.
        attributes["at"] = f"{time.time():.6f}"
        entry = self._formatter(tag, timestamp, str(payload), attributes)
        with self._lock:
            try:
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(entry)
            except Exception as exc:  # pragma: no cover - defensive
                logger.error(
                    "conversation log append failed",
                    extra={"error": str(exc), "tag": tag, "path": str(self._path)},
                )
                raise
        self._notify_summarization()
        return timestamp

    def _parse_line(self, line: str) -> tuple[str, str, str] | None:
        parsed = self._parse_line_attrs(line)
        if parsed is None:
            return None
        tag, attributes, payload = parsed
        return tag, attributes.get("timestamp", ""), payload

    def _parse_line_attrs(self, line: str) -> tuple[str, dict[str, str], str] | None:
        stripped = line.strip()
        if not stripped.startswith("<") or "</" not in stripped:
            return None
        open_end = stripped.find(">")
        if open_end == -1:
            return None
        open_tag_content = stripped[1:open_end]
        if " " in open_tag_content:
            tag, attr_string = open_tag_content.split(" ", 1)
        else:
            tag, attr_string = open_tag_content, ""
        close_start = stripped.rfind("</")
        close_end = stripped.rfind(">")
        if close_start == -1 or close_end == -1:
            return None
        closing_tag = stripped[close_start + 2 : close_end]
        if closing_tag != tag:
            return None
        payload = stripped[open_end + 1 : close_start]
        attributes: dict[str, str] = {
            match.group(1): unescape(match.group(2)) for match in _ATTR_PATTERN.finditer(attr_string)
        }
        # Logs written before the wire rename carry the old tag and kind names: read them as the current ones.
        if "source" in attributes:
            attributes["source"] = wire.canonical_kind(attributes["source"])
        return wire.canonical_tag(tag), attributes, _decode_payload(payload)

    def _read_lines(self) -> list[str]:
        with self._lock:
            try:
                lines = split_log_lines(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                lines = []
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("conversation log read failed", extra={"error": str(exc), "path": str(self._path)})
                raise
        return lines

    def iter_entries(self) -> Iterator[tuple[str, str, str]]:
        for line in self._read_lines():
            item = self._parse_line(line)
            if item is not None:
                yield item

    def iter_records(self) -> Iterator[tuple[str, dict[str, str], str]]:
        """Like ``iter_entries`` but with every attribute (timestamp, source, turn)."""

        for line in self._read_lines():
            item = self._parse_line_attrs(line)
            if item is not None:
                yield item

    def load_transcript(self) -> str:
        parts: list[str] = []
        for tag, timestamp, payload in self.iter_entries():
            safe_payload = escape(payload, quote=False)
            if timestamp:
                parts.append(f'<{tag} timestamp="{timestamp}">{safe_payload}</{tag}>')
            else:
                parts.append(f"<{tag}>{safe_payload}</{tag}>")
        return "\n".join(parts)

    def record_user_message(self, content: str) -> None:
        timestamp = self._append(wire.USER_MESSAGE, content)
        self._working_memory_log.append_entry(wire.USER_MESSAGE, content, timestamp)

    def record_execution_message(self, content: str, kind: str | None = None) -> None:
        """Record a non-user inbound event; ``kind`` is the event kind (execution, watcher, trigger, heartbeat).
        It is stored as the line's ``source`` attribute, which old lines lack."""

        timestamp = self._append(wire.EXECUTION_MESSAGE, content, source=kind)
        self._working_memory_log.append_entry(wire.EXECUTION_MESSAGE, content, timestamp)

    def record_reply(self, content: str) -> None:
        timestamp = self._append(wire.ASSISTANT_REPLY, content)
        self._working_memory_log.append_entry(wire.ASSISTANT_REPLY, content, timestamp)

    def record_wait(self, reason: str) -> None:
        """Record a wait marker that should not reach the user-facing chat history."""
        timestamp = self._append("wait", reason)
        self._working_memory_log.append_entry("wait", reason, timestamp)

    def _notify_summarization(self) -> None:
        settings = get_settings()
        if not settings.summarization_enabled:
            return

        try:
            from .summarization import schedule_summarization
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(
                "summarization scheduler unavailable",
                extra={"error": str(exc)},
            )
            return

        try:
            schedule_summarization()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "failed to schedule summarization",
                extra={"error": str(exc)},
            )

    def to_chat_messages(self) -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        for tag, timestamp, payload in self.iter_entries():
            normalized_timestamp = timestamp or None
            if tag == wire.USER_MESSAGE:
                messages.append(ChatMessage(role="user", content=payload, timestamp=normalized_timestamp))
            elif tag == wire.ASSISTANT_REPLY:
                messages.append(ChatMessage(role="assistant", content=payload, timestamp=normalized_timestamp))
            elif tag == "wait":
                # Wait markers are orchestration metadata and must not surface to the user
                continue
        return messages

    def clear(self) -> None:
        with self._lock:
            try:
                if self._path.exists():
                    self._path.unlink()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("conversation log clear failed", extra={"error": str(exc), "path": str(self._path)})
            finally:
                self._ensure_directory()
        try:
            self._working_memory_log.clear()
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(
                "working memory clear skipped",
                extra={"error": str(exc)},
            )


_conversation_log = ConversationLog(_CONVERSATION_LOG_PATH)


def get_conversation_log() -> ConversationLog:
    return _conversation_log


__all__ = ["ConversationLog", "get_conversation_log"]
