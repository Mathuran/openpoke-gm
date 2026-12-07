"""Metering of every LLM call: the benchmark's meter and the app's always-on LLM trace.

`request_chat_completion` is the single chokepoint for all of OpenPoke's LLM traffic, so
recording here covers the interaction agent, execution agents, the email search task,
the summarizer and the importance classifier without touching their call sites.

Two modes:
- ``OPENPOKE_LLM_TRACE`` set (benchmarks): one JSON line per call goes to that file. The
  harness also enables the meter itself, with a spend cap.
- unset (the app): the meter is on with the trace at ``data_dir() / "llm_trace.jsonl"``,
  resolved at write time because ``OPENPOKE_DATA_DIR`` may be set after import. The QA
  activity feed reads it.

Either way the request messages of each call go to ``data_dir() / "llm_prompts.jsonl"``,
keyed by the call ``id`` and capped at ``PROMPT_CAP_BYTES``, so trace lines stay small.
Trace writes never raise into a turn.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..utils.turn_context import current_turn

# Substring of the calling module's name -> the role it plays in OpenPoke.
_PURPOSES = (
    ("interaction_agent", "interaction"),
    ("search_email", "search"),
    ("history_search", "helper_search"),
    ("execution_agent", "execution"),
    ("summariz", "summarizer"),
    ("importance", "classifier"),
    ("judge", "judge"),
)

TRACE_FILE = "llm_trace.jsonl"
PROMPTS_FILE = "llm_prompts.jsonl"
PROMPT_CAP_BYTES = 50_000  # per call, in llm_prompts.jsonl
MAX_CALLS_IN_MEMORY = 5_000
# The app's default trace files rotate to ``<name>.1`` past these sizes.
TRACE_ROTATE_BYTES = 20_000_000
PROMPTS_ROTATE_BYTES = 50_000_000


def purpose_of(module: str) -> str:
    for needle, purpose in _PURPOSES:
        if needle in module:
            return purpose
    return "other"


class BudgetExceededError(RuntimeError):
    """Raised when the configured spend cap has been passed."""


@dataclass
class CallRecord:
    purpose: str
    model: str
    started: float  # time.monotonic()
    ended: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    cost_source: str = "none"  # "provider" when the response carried usage.cost
    prompt_chars: int = 0
    n_messages: int = 0
    n_tools: int = 0
    tool_calls: list[dict[str, str]] = field(default_factory=list)  # [{name, arguments}]
    reply: str = ""
    error: str | None = None
    id: str = ""  # unique per call; the key into llm_prompts.jsonl
    ts: float = 0.0  # wall clock (time.time()) when the call started
    turn: str | None = None  # interaction agent turn the call ran under (see utils.turn_context)

    @property
    def latency(self) -> float:
        return max(0.0, self.ended - self.started)


def _data_dir() -> Path:
    from ..config import data_dir

    return data_dir()


def _shrink_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep = max(0, limit - 40)
    head = keep * 2 // 3
    tail = keep - head
    return f"{text[:head]}\n…[{len(text) - keep} chars cut]…\n{text[len(text) - tail :] if tail else ''}"


def _shrink_message(message: Any, limit: int) -> Any:
    if not isinstance(message, dict):
        return _shrink_text(str(message), limit)
    out = dict(message)
    content = out.get("content")
    if isinstance(content, str):
        out["content"] = _shrink_text(content, limit)
    elif isinstance(content, list):
        blocks = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                block = {**block, "text": _shrink_text(block["text"], limit)}
            blocks.append(block)
        out["content"] = blocks
    return out


def cap_messages(messages: list[Any], cap: int = PROMPT_CAP_BYTES) -> tuple[Any, bool]:
    """Fit request messages into ``cap`` bytes of JSON. Returns (messages, truncated).

    Long contents are cut in the middle first; then the oldest messages after the
    first (system) one are dropped; as a last resort the JSON text itself is cut.
    """

    text = json.dumps(messages, default=str)
    if len(text) <= cap:
        return messages, False
    per = max(200, cap // max(1, len(messages)) - 200)
    out = [_shrink_message(m, per) for m in messages]
    dropped = 0
    while len(out) > 2 and len(json.dumps(out, default=str)) > cap - 100:
        out.pop(1)
        dropped += 1
    if dropped:
        out.insert(1, {"role": "note", "content": f"[{dropped} earlier messages dropped to fit {cap} bytes]"})
    text = json.dumps(out, default=str)
    if len(text) > cap:
        cut = text[:cap]
        while cut and len(json.dumps(cut)) > cap:  # quoting a JSON string escapes its quotes
            cut = cut[: int(len(cut) * 0.9)]
        return cut, True
    return out, True


class Meter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self.enabled = False
        # Only the most recent MAX_CALLS_IN_MEMORY calls stay in memory; ``mark``
        # and ``since`` count every call ever made, and spend totals never forget.
        self.calls: list[CallRecord] = []
        self._dropped = 0
        self._spent_total = 0.0
        self._spent_judge = 0.0
        self.max_calls = MAX_CALLS_IN_MEMORY
        self.in_flight = 0
        self.max_usd: float | None = None
        self.trace_path: str | None = None
        self._default_trace = False

    def enable(self, *, trace_path: str | None = None, max_usd: float | None = None) -> None:
        self.enabled = True
        self.trace_path = trace_path
        self._default_trace = False
        self.max_usd = max_usd

    def enable_default(self) -> None:
        """The app's mode: trace to ``data_dir() / llm_trace.jsonl``, resolved per write."""

        self.enabled = True
        self.trace_path = None
        self._default_trace = True

    def trace_file(self) -> Path | None:
        if self.trace_path:
            return Path(self.trace_path)
        if self._default_trace:
            return _data_dir() / TRACE_FILE
        return None

    @staticmethod
    def prompts_file() -> Path:
        return _data_dir() / PROMPTS_FILE

    def spent(self, *, include_judge: bool = True) -> float:
        with self._lock:
            return self._spent_total if include_judge else self._spent_total - self._spent_judge

    def begin(
        self, model: str, payload: dict[str, Any], caller_module: str, *, purpose: str | None = None
    ) -> CallRecord | None:
        """Start a call: refuse it past the spend cap, else record it. ``purpose`` overrides the one guessed from the
        caller's module name, for calls that are not chat completions (the Jev decision model)."""

        if not self.enabled:
            return None
        if self.max_usd is not None and self.spent() > self.max_usd:
            raise BudgetExceededError(f"spend cap ${self.max_usd:.2f} exceeded (spent ${self.spent():.2f})")
        messages = payload.get("messages") or []
        record = CallRecord(
            purpose=purpose or purpose_of(caller_module),
            model=model,
            started=time.monotonic(),
            prompt_chars=len(json.dumps(messages, default=str)),
            n_messages=len(messages),
            n_tools=len(payload.get("tools") or []),
            id="llm_" + uuid.uuid4().hex[:16],
            ts=time.time(),
            turn=current_turn(),
        )
        with self._lock:
            self.in_flight += 1
        self._write_prompt(record, payload)
        return record

    def end(self, record: CallRecord | None, response: dict[str, Any] | None = None, error: str | None = None) -> None:
        if record is None:
            return
        record.ended = time.monotonic()
        record.error = error
        if response:
            usage = response.get("usage") or {}
            record.prompt_tokens = int(usage.get("prompt_tokens") or 0)
            record.completion_tokens = int(usage.get("completion_tokens") or 0)
            details = usage.get("prompt_tokens_details") or {}
            record.cached_tokens = int(details.get("cached_tokens") or 0)
            if usage.get("cost") is not None:
                record.cost_usd = float(usage["cost"])
                record.cost_source = "provider"
            message = ((response.get("choices") or [{}])[0].get("message")) or {}
            record.reply = (message.get("content") or "")[:2000]
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = function.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, default=str)
                record.tool_calls.append({"name": function.get("name") or "", "arguments": arguments[:2000]})
        with self._lock:
            self.in_flight -= 1
            self.calls.append(record)
            self._spent_total += record.cost_usd
            if record.purpose == "judge":
                self._spent_judge += record.cost_usd
            excess = len(self.calls) - self.max_calls
            if excess > 0:
                del self.calls[:excess]
                self._dropped += excess
        self._write_trace(record)

    def mark(self) -> int:
        """Index to pass to `since` later, to get only the calls made after this point."""
        with self._lock:
            return self._dropped + len(self.calls)

    def since(self, mark: int) -> list[CallRecord]:
        with self._lock:
            return list(self.calls[max(0, mark - self._dropped) :])

    # ---- trace files (never raise) --------------------------------------
    def _append_line(self, path: Path, line: str, rotate_bytes: int | None) -> None:
        with self._file_lock:
            if rotate_bytes is not None:
                try:
                    if path.stat().st_size > rotate_bytes:
                        os.replace(path, path.with_name(path.name + ".1"))
                except FileNotFoundError:
                    pass
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)

    def _write_trace(self, record: CallRecord) -> None:
        try:
            path = self.trace_file()
            if path is None:
                return
            line = json.dumps({**asdict(record), "latency": record.latency}, default=str) + "\n"
            self._append_line(path, line, TRACE_ROTATE_BYTES if self._default_trace else None)
        except Exception:
            pass

    def _write_prompt(self, record: CallRecord, payload: dict[str, Any]) -> None:
        try:
            tools = [
                ((t.get("function") or {}).get("name") or t.get("name") or "") if isinstance(t, dict) else str(t)
                for t in payload.get("tools") or []
            ][:200]
            entry: dict[str, Any] = {
                "id": record.id,
                "ts": record.ts,
                "turn": record.turn,
                "model": record.model,
                "purpose": record.purpose,
                "tools": tools,
                "truncated": False,
            }
            # The whole line, metadata included, stays within PROMPT_CAP_BYTES.
            budget = PROMPT_CAP_BYTES - len(json.dumps(entry, default=str)) - 64
            entry["messages"], entry["truncated"] = cap_messages(list(payload.get("messages") or []), budget)
            line = json.dumps(entry, default=str) + "\n"
            self._append_line(self.prompts_file(), line, PROMPTS_ROTATE_BYTES)
        except Exception:
            pass

    def clear_files(self) -> None:
        """Delete the app's trace and prompt files (chat history reset)."""

        paths = [self.prompts_file()]
        if self._default_trace:
            paths.append(_data_dir() / TRACE_FILE)
        with self._file_lock:
            for path in paths:
                for candidate in (path, path.with_name(path.name + ".1")):
                    try:
                        candidate.unlink()
                    except FileNotFoundError:
                        pass
                    except Exception:
                        pass


METER = Meter()

if os.getenv("OPENPOKE_LLM_TRACE"):
    METER.enable(trace_path=os.environ["OPENPOKE_LLM_TRACE"])
else:
    METER.enable_default()

__all__ = ["METER", "BudgetExceededError", "CallRecord", "Meter", "cap_messages", "purpose_of"]
