"""Opt-in metering of every LLM call (used by the benchmarks; a no-op until enabled).

`request_chat_completion` is the single chokepoint for all of OpenPoke's LLM traffic, so
recording here covers the interaction agent, execution agents, the email search task,
the summarizer and the importance classifier without touching their call sites.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

# Substring of the calling module's name -> the role it plays in OpenPoke.
_PURPOSES = (
    ("interaction_agent", "interaction"),
    ("search_email", "search"),
    ("execution_agent", "execution"),
    ("summariz", "summarizer"),
    ("importance", "classifier"),
    ("judge", "judge"),
)


def purpose_of(module: str) -> str:
    for needle, purpose in _PURPOSES:
        if needle in module:
            return purpose
    return "other"


class BudgetExceeded(RuntimeError):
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
    tool_calls: List[Dict[str, str]] = field(default_factory=list)  # [{name, arguments}]
    reply: str = ""
    error: Optional[str] = None

    @property
    def latency(self) -> float:
        return max(0.0, self.ended - self.started)


class Meter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.enabled = False
        self.calls: List[CallRecord] = []
        self.in_flight = 0
        self.max_usd: Optional[float] = None
        self.trace_path: Optional[str] = None

    def enable(self, *, trace_path: Optional[str] = None, max_usd: Optional[float] = None) -> None:
        self.enabled = True
        self.trace_path = trace_path
        self.max_usd = max_usd

    def spent(self, *, include_judge: bool = True) -> float:
        with self._lock:
            return sum(c.cost_usd for c in self.calls if include_judge or c.purpose != "judge")

    def begin(self, model: str, payload: Dict[str, Any], caller_module: str) -> Optional[CallRecord]:
        if not self.enabled:
            return None
        if self.max_usd is not None and self.spent() > self.max_usd:
            raise BudgetExceeded(f"spend cap ${self.max_usd:.2f} exceeded (spent ${self.spent():.2f})")
        messages = payload.get("messages") or []
        record = CallRecord(
            purpose=purpose_of(caller_module),
            model=model,
            started=time.monotonic(),
            prompt_chars=len(json.dumps(messages, default=str)),
            n_messages=len(messages),
            n_tools=len(payload.get("tools") or []),
        )
        with self._lock:
            self.in_flight += 1
        return record

    def end(self, record: Optional[CallRecord], response: Optional[Dict[str, Any]] = None, error: Optional[str] = None) -> None:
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
        if self.trace_path:
            try:
                with open(self.trace_path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({**asdict(record), "latency": record.latency}) + "\n")
            except OSError:
                pass

    def mark(self) -> int:
        """Index to pass to `since` later, to get only the calls made after this point."""
        with self._lock:
            return len(self.calls)

    def since(self, mark: int) -> List[CallRecord]:
        with self._lock:
            return list(self.calls[mark:])


METER = Meter()

if os.getenv("OPENPOKE_LLM_TRACE"):
    METER.enable(trace_path=os.environ["OPENPOKE_LLM_TRACE"])

__all__ = ["BudgetExceeded", "CallRecord", "METER", "Meter", "purpose_of"]
