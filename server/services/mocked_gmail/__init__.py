"""Mocked Gmail: a local, multi-account Gmail clone that speaks Composio's tool protocol.

It runs as a service beside OpenPoke: mailboxes, threads, labels, drafts, search
and delivery between accounts. Select it in the Settings modal (stored in settings.json) or with OPENPOKE_GMAIL_BACKEND=mock.
Design notes and roadmap: .claude/plans/mocked-gmail-plan.md.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from ...config import Settings, get_settings
from ...logging_config import logger
from .clock import Clock, FrozenClock, SystemClock, parse_duration
from .fake_composio import FakeComposio
from .simulator import AuditEntry, MockGmail, MockGmailNotConnected

_LOCK = threading.Lock()
_INSTANCE: Optional[MockGmail] = None


def build_mock_gmail(settings: Optional[Settings] = None, *, clock: Optional[Clock] = None) -> MockGmail:
    resolved = settings or get_settings()
    raw_path = (resolved.mock_gmail_state_path or "").strip()
    state_path = None if raw_path.lower() in ("", "memory", "none") else Path(raw_path)
    mock = MockGmail(
        user_email=resolved.mock_gmail_user_email,
        user_name=resolved.mock_gmail_user_name,
        clock=clock,
        state_path=state_path,
        strict=resolved.mock_gmail_strict,
        auto_connect=resolved.mock_gmail_auto_connect,
        public_url=resolved.mock_gmail_public_url or f"http://localhost:{resolved.server_port}",
    )
    if resolved.mock_gmail_seed == "demo" and not mock.mailbox().messages:
        mock.seed_demo()
    return mock


def get_mock_gmail() -> MockGmail:
    """The process-wide mock (created from settings on first use)."""

    global _INSTANCE
    with _LOCK:
        if _INSTANCE is None:
            _INSTANCE = build_mock_gmail()
            box = _INSTANCE.mailbox()
            logger.warning(
                "Mock Gmail loaded: mailbox %s (%d messages); no real email is sent through it",
                box.email,
                len(box.messages),
            )
        return _INSTANCE


def set_mock_gmail(mock: Optional[MockGmail]) -> None:
    """Replace the process-wide mock (tests)."""

    global _INSTANCE
    with _LOCK:
        _INSTANCE = mock


__all__ = [
    "AuditEntry",
    "Clock",
    "FakeComposio",
    "FrozenClock",
    "MockGmail",
    "MockGmailNotConnected",
    "SystemClock",
    "build_mock_gmail",
    "get_mock_gmail",
    "parse_duration",
    "set_mock_gmail",
]
