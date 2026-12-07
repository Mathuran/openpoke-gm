"""Execution agent log management with structured XML-style tags."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from html import escape, unescape
from pathlib import Path

from ...config import data_dir
from ...logging_config import logger
from ...utils.log_lines import split_log_lines
from ...utils.timezones import now_in_user_timezone
from ...utils.turn_context import current_turn

_DATA_DIR = data_dir()
_EXECUTION_LOG_DIR = _DATA_DIR / "execution_agents"


def _slugify(name: str) -> str:
    """Convert agent name to filesystem-safe slug."""
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in name.strip()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "agent"


def _encode_payload(payload: str) -> str:
    """Encode payload for storage."""
    normalized = payload.replace("\r\n", "\n").replace("\r", "\n")
    collapsed = normalized.replace("\n", "\\n")
    return escape(collapsed, quote=False)


def _decode_payload(payload: str) -> str:
    """Decode payload from storage."""
    return unescape(payload).replace("\\n", "\n")


_ATTR_PATTERN = re.compile(r"(\w+)\s*=\s*\"([^\"]*)\"")


class ExecutionAgentLogStore:
    """Append-only log for execution agents with XML-style tags."""

    def __init__(self, base_dir: Path):
        self._base_dir = base_dir
        self._locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()
        self._ensure_directory()

    def _ensure_directory(self) -> None:
        try:
            self._base_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            logger.warning(f"Failed to create directory: {exc}")

    def _lock_for(self, agent_name: str) -> threading.Lock:
        """Get or create a lock for an agent."""
        slug = _slugify(agent_name)
        with self._global_lock:
            if slug not in self._locks:
                self._locks[slug] = threading.Lock()
            return self._locks[slug]

    def _log_path(self, agent_name: str) -> Path:
        """Get log file path for an agent."""
        return self._base_dir / f"{_slugify(agent_name)}.log"

    def _append(self, agent_name: str, tag: str, payload: str) -> None:
        """Append an entry with the given tag."""
        encoded = _encode_payload(str(payload))
        timestamp = now_in_user_timezone("%Y-%m-%d %H:%M:%S")
        # The interaction agent turn that dispatched this agent (activity feed); prompts
        # re-render lines from (tag, timestamp, payload), so they never see it.
        turn = current_turn()
        turn_attr = f' turn="{escape(turn, quote=True)}"' if turn else ""
        at_attr = f' at="{time.time():.6f}"'  # sub-second order for the activity feed
        entry = f'<{tag}{turn_attr}{at_attr} timestamp="{timestamp}">{encoded}</{tag}>\n'

        with self._lock_for(agent_name):
            try:
                with self._log_path(agent_name).open("a", encoding="utf-8") as handle:
                    handle.write(entry)
            except Exception as exc:
                logger.error(f"Failed to append to log: {exc}")

    def _parse_line(self, line: str) -> tuple[str, str, str] | None:
        """Parse a single log line."""
        parsed = self._parse_line_attrs(line)
        if parsed is None:
            return None
        tag, attributes, payload = parsed
        return tag, attributes.get("timestamp", ""), payload

    def _parse_line_attrs(self, line: str) -> tuple[str, dict[str, str], str] | None:
        """Parse a single log line, keeping every attribute."""
        stripped = line.strip()
        if not (stripped.startswith("<") and "</" in stripped):
            return None

        open_end = stripped.find(">")
        close_start = stripped.rfind("</")
        close_end = stripped.rfind(">")

        if open_end == -1 or close_start == -1 or close_end == -1:
            return None

        open_tag_content = stripped[1:open_end]
        if " " in open_tag_content:
            tag, attr_string = open_tag_content.split(" ", 1)
        else:
            tag, attr_string = open_tag_content, ""

        closing_tag = stripped[close_start + 2 : close_end]
        if closing_tag != tag:
            return None

        attributes: dict[str, str] = {
            match.group(1): unescape(match.group(2)) for match in _ATTR_PATTERN.finditer(attr_string)
        }
        payload = _decode_payload(stripped[open_end + 1 : close_start])
        return tag, attributes, payload

    def record_request(self, agent_name: str, instructions: str) -> None:
        """Record an incoming request from the interaction agent."""
        self._append(agent_name, "agent_request", instructions)

    def record_action(self, agent_name: str, description: str) -> None:
        """Record an agent action (tool call)."""
        self._append(agent_name, "agent_action", description)

    def record_tool_response(self, agent_name: str, tool_name: str, response: str) -> None:
        """Record the response from a tool."""
        self._append(agent_name, "tool_response", f"{tool_name}: {response}")

    def record_agent_response(self, agent_name: str, response: str) -> None:
        """Record the agent's final response."""
        self._append(agent_name, "agent_response", response)

    def iter_entries(self, agent_name: str) -> Iterator[tuple[str, str, str]]:
        """Iterate over all log entries for an agent."""
        for line in self._read_lines(agent_name):
            parsed = self._parse_line(line)
            if parsed is not None:
                yield parsed

    def iter_records(self, agent_name: str) -> Iterator[tuple[str, dict[str, str], str]]:
        """Like ``iter_entries`` but with every attribute (timestamp, turn)."""
        for line in self._read_lines(agent_name):
            parsed = self._parse_line_attrs(line)
            if parsed is not None:
                yield parsed

    def _read_lines(self, agent_name: str) -> list[str]:
        path = self._log_path(agent_name)
        with self._lock_for(agent_name):
            try:
                lines = split_log_lines(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                lines = []
            except Exception as exc:
                logger.error(f"Failed to read log: {exc}")
                lines = []
        return lines

    def load_transcript(self, agent_name: str) -> str:
        """Load the full transcript for inclusion in system prompt."""
        parts: list[str] = []
        for tag, timestamp, payload in self.iter_entries(agent_name):
            escaped = escape(payload, quote=False)
            if timestamp:
                parts.append(f'<{tag} timestamp="{timestamp}">{escaped}</{tag}>')
            else:
                parts.append(f"<{tag}>{escaped}</{tag}>")
        return "\n".join(parts)

    def load_recent(self, agent_name: str, limit: int = 10) -> list[tuple[str, str, str]]:
        """Load recent log entries."""
        entries = list(self.iter_entries(agent_name))
        return entries[-limit:] if entries else []

    def list_agents(self) -> list[str]:
        """List all agents with logs."""
        try:
            return sorted(path.stem for path in self._base_dir.glob("*.log"))
        except Exception as exc:
            logger.error(f"Failed to list agents: {exc}")
            return []

    def clear(self) -> None:
        """Clear all execution agent logs."""
        try:
            for log_file in self._base_dir.glob("*.log"):
                log_file.unlink()
            logger.info("Cleared all execution agent logs")
        except Exception as exc:
            logger.error(f"Failed to clear execution logs: {exc}")


_execution_agent_log_store = ExecutionAgentLogStore(_EXECUTION_LOG_DIR)


def get_execution_agent_log_store() -> ExecutionAgentLogStore:
    """Get the singleton log store instance."""
    return _execution_agent_log_store
