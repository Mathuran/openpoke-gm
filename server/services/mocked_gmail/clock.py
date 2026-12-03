"""Injectable clocks so time-relative Gmail behaviour is testable."""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional, Union

_DURATION_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([smhdw])\s*$", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

DurationLike = Union[str, int, float, timedelta]


def parse_duration(value: DurationLike) -> timedelta:
    """Parse '10m', '-2h', '3d', seconds, or a timedelta into a timedelta.

    Note: here 'm' means minutes (simulator convenience). This is NOT Gmail query
    syntax, where `newer_than:10m` means ten *months*.
    """

    if isinstance(value, timedelta):
        return value
    if isinstance(value, (int, float)):
        return timedelta(seconds=value)
    match = _DURATION_RE.match(str(value))
    if not match:
        raise ValueError(f"Invalid duration: {value!r} (expected e.g. '10m', '-2h', '3d')")
    amount, unit = match.groups()
    return timedelta(seconds=float(amount) * _UNIT_SECONDS[unit.lower()])


class Clock:
    """Source of 'now' for the mock mailbox. Always returns aware UTC datetimes."""

    def now(self) -> datetime:  # pragma: no cover - interface
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FrozenClock(Clock):
    """A clock that only moves when told to."""

    def __init__(self, start: Optional[datetime] = None) -> None:
        self._lock = threading.Lock()
        self._now = _ensure_utc(start or datetime.now(timezone.utc))

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def set(self, value: datetime) -> None:
        with self._lock:
            self._now = _ensure_utc(value)

    def advance(self, delta: DurationLike) -> datetime:
        with self._lock:
            self._now = self._now + parse_duration(delta)
            return self._now


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["Clock", "SystemClock", "FrozenClock", "parse_duration"]
