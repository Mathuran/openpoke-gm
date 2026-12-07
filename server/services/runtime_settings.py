"""Settings the user changes while the app runs (the Settings modal), persisted as JSON.

Stored at ``data_dir() / "settings.json"``. Precedence for each key: the stored value, else the
environment (only ``gmail_backend`` has one: ``OPENPOKE_GMAIL_BACKEND``), else the default. With no
stored file the app therefore behaves exactly as it did before this store existed, which is how the
benchmark harness (fresh ``OPENPOKE_DATA_DIR`` + ``OPENPOKE_GMAIL_BACKEND=mock``) keeps working.

The file is read on every access (it is tiny), so a value written by one request is seen by the next
call anywhere in the process, unlike the ``lru_cache``d ``get_settings()``. Writes are atomic.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..config import data_dir

GMAIL_BACKENDS = ("composio", "mock")
DEFAULT_GMAIL_BACKEND = "composio"
GMAIL_BACKEND_ENV = "OPENPOKE_GMAIL_BACKEND"

DEFAULT_WATCHER_POLL_SECONDS = 60.0
MIN_WATCHER_POLL_SECONDS = 5.0
MAX_WATCHER_POLL_SECONDS = 86400.0

_LOCK = threading.RLock()


@dataclass(frozen=True)
class RuntimeSettings:
    gmail_backend: str
    watcher_poll_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def settings_path() -> Path:
    # Resolved on each call so OPENPOKE_DATA_DIR changes (tests, benchmarks) are honoured.
    return data_dir() / "settings.json"


def _read_stored() -> dict[str, Any]:
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def normalize_gmail_backend(value: Any) -> str | None:
    """``"composio"`` / ``"mock"`` (case and whitespace insensitive), or None when not valid."""

    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    return candidate if candidate in GMAIL_BACKENDS else None


def normalize_poll_seconds(value: Any) -> float | None:
    """A finite number of seconds at or above the minimum, or None when not valid."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = float(value)
    if seconds != seconds or seconds < MIN_WATCHER_POLL_SECONDS or seconds > MAX_WATCHER_POLL_SECONDS:
        return None
    return seconds


def get_runtime_settings() -> RuntimeSettings:
    """Current values: stored, else env, else default. An invalid stored or env value is ignored."""

    with _LOCK:
        stored = _read_stored()
    backend = (
        normalize_gmail_backend(stored.get("gmail_backend"))
        or normalize_gmail_backend(os.getenv(GMAIL_BACKEND_ENV))
        or DEFAULT_GMAIL_BACKEND
    )
    poll = normalize_poll_seconds(stored.get("watcher_poll_seconds")) or DEFAULT_WATCHER_POLL_SECONDS
    return RuntimeSettings(gmail_backend=backend, watcher_poll_seconds=poll)


def get_gmail_backend() -> str:
    return get_runtime_settings().gmail_backend


def get_watcher_poll_seconds() -> float:
    return get_runtime_settings().watcher_poll_seconds


def update_runtime_settings(changes: Mapping[str, Any]) -> RuntimeSettings:
    """Validate ``changes`` (a partial update) and persist them, leaving other stored keys alone.

    Raises ``ValueError`` naming the offending key, before anything is written.
    """

    clean: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "gmail_backend":
            backend = normalize_gmail_backend(value)
            if backend is None:
                raise ValueError(f"gmail_backend must be one of {', '.join(GMAIL_BACKENDS)}")
            clean[key] = backend
        elif key == "watcher_poll_seconds":
            seconds = normalize_poll_seconds(value)
            if seconds is None:
                raise ValueError(
                    f"watcher_poll_seconds must be a number from {MIN_WATCHER_POLL_SECONDS:g} to {MAX_WATCHER_POLL_SECONDS:g}"
                )
            clean[key] = seconds
        else:
            raise ValueError(f"unknown setting: {key}")

    with _LOCK:
        if clean:
            _write({**_read_stored(), **clean})
        return get_runtime_settings()


def _write(payload: dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


__all__ = [
    "DEFAULT_GMAIL_BACKEND",
    "DEFAULT_WATCHER_POLL_SECONDS",
    "GMAIL_BACKENDS",
    "MIN_WATCHER_POLL_SECONDS",
    "RuntimeSettings",
    "get_gmail_backend",
    "get_runtime_settings",
    "get_watcher_poll_seconds",
    "normalize_gmail_backend",
    "settings_path",
    "update_runtime_settings",
]
