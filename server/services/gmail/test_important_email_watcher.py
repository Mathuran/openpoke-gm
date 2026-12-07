"""Watcher alerts carry the classifier's urgency into the event queue."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from server.services.conversation import event_queue
from server.services.gmail import important_email_watcher as iw
from server.services.gmail.importance_classifier import Importance
from server.services.gmail.processing import ProcessedEmail
from server.services.gmail.seen_store import GmailSeenStore


def _email(i: int) -> ProcessedEmail:
    return ProcessedEmail(
        id=f"m{i}",
        thread_id=None,
        query="q",
        subject=f"s{i}",
        sender="a@b.test",
        recipient="me@x.test",
        timestamp=datetime.now(UTC),
        label_ids=[],
        clean_text="x",
        has_attachments=False,
        attachment_count=0,
        attachment_filenames=[],
    )


@pytest.fixture
def watcher(tmp_path):
    return iw.ImportantEmailWatcher(seen_store=GmailSeenStore(tmp_path / "seen.json"))


async def test_dispatch_defaults_to_urgent_and_passes_flag(watcher, monkeypatch):
    sent = []

    async def submit(event):
        sent.append(event)

    monkeypatch.setattr(event_queue, "submit", submit)
    await watcher._dispatch_summary("OTP 123")
    await watcher._dispatch_summary("Package ships Friday", urgent=False)
    assert [(e.kind, e.urgent) for e in sent] == [("watcher", True), ("watcher", False)]
    assert "Package ships Friday" in sent[1].text


async def test_poll_passes_each_emails_urgency(watcher, monkeypatch):
    emails = [_email(1), _email(2), _email(3)]
    verdicts = {
        "m1": Importance("Server down", urgent=True),
        "m2": Importance("Receipt FYI", urgent=False),
        "m3": "plain string from an old-style classifier",
    }
    dispatched = []

    async def classify(email):
        return verdicts[email.id]

    async def dispatch(summary, urgent=True):
        dispatched.append((str(summary), urgent))

    monkeypatch.setattr(iw, "classify_email_importance", classify)
    monkeypatch.setattr(watcher, "_dispatch_summary", dispatch)
    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: "u")
    monkeypatch.setattr(iw, "execute_gmail_tool", lambda *a, **k: {})
    monkeypatch.setattr(iw, "parse_gmail_fetch_response", lambda *a, **k: (emails, None))
    watcher._has_seeded_initial_snapshot = True
    await watcher._poll_once()
    assert dispatched == [
        ("Server down", True),
        ("Receipt FYI", False),
        ("plain string from an old-style classifier", True),
    ]


# -- poll rate comes from the runtime settings and a change wakes a sleeping watcher ------------------


@pytest.fixture
def fast_settings(tmp_path, monkeypatch):
    """A data dir of its own and a tiny minimum, so a "new rate" can be fractions of a second."""

    from server.services import runtime_settings as rs

    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENPOKE_GMAIL_BACKEND", raising=False)
    monkeypatch.setattr(rs, "MIN_WATCHER_POLL_SECONDS", 0.01)
    return rs


async def _until(predicate, timeout: float = 2.0) -> None:
    import asyncio

    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.005)


async def test_poll_interval_follows_the_setting(watcher, fast_settings):
    assert watcher._poll_interval == 60.0
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 17})
    assert watcher._poll_interval == 17.0


async def test_constructor_interval_still_overrides(tmp_path, fast_settings):
    fixed = iw.ImportantEmailWatcher(poll_interval_seconds=42, seen_store=GmailSeenStore(tmp_path / "s.json"))
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 17})
    assert fixed._poll_interval == 42


async def test_rate_change_wakes_a_sleeping_watcher(watcher, fast_settings, monkeypatch):
    import asyncio

    polls = []

    async def poll_once():
        polls.append(asyncio.get_running_loop().time())

    monkeypatch.setattr(watcher, "_poll_once", poll_once)
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 3600})
    await watcher.start()
    try:
        await _until(lambda: len(polls) == 1)
        await asyncio.sleep(0.05)
        assert len(polls) == 1  # asleep for an hour

        fast_settings.update_runtime_settings({"watcher_poll_seconds": 0.02})
        watcher.wake()
        await _until(lambda: len(polls) >= 2)  # polled at once, not after the old hour-long sleep
        assert polls[1] - polls[0] < 1.0
    finally:
        await watcher.stop()


async def test_a_longer_rate_extends_the_wait_instead_of_polling(watcher, fast_settings, monkeypatch):
    import asyncio

    polls = []

    async def poll_once():
        polls.append(1)

    monkeypatch.setattr(watcher, "_poll_once", poll_once)
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 0.1})
    await watcher.start()
    try:
        await _until(lambda: len(polls) == 1)
        fast_settings.update_runtime_settings({"watcher_poll_seconds": 3600})
        watcher.wake()
        await asyncio.sleep(0.3)  # would have polled ~3 times at the old rate
        assert len(polls) == 1
    finally:
        await watcher.stop()


async def test_without_a_wake_the_new_rate_waits_for_the_current_sleep(watcher, fast_settings, monkeypatch):
    """Documents why wake() exists: the interval is only re-read when the sleep ends or is woken."""

    import asyncio

    polls = []

    async def poll_once():
        polls.append(1)

    monkeypatch.setattr(watcher, "_poll_once", poll_once)
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 3600})
    await watcher.start()
    try:
        await _until(lambda: len(polls) == 1)
        fast_settings.update_runtime_settings({"watcher_poll_seconds": 0.02})
        await asyncio.sleep(0.15)
        assert len(polls) == 1
    finally:
        await watcher.stop()


async def test_wake_from_another_thread(watcher, fast_settings, monkeypatch):
    import asyncio

    polls = []

    async def poll_once():
        polls.append(1)

    monkeypatch.setattr(watcher, "_poll_once", poll_once)
    fast_settings.update_runtime_settings({"watcher_poll_seconds": 3600})
    await watcher.start()
    try:
        await _until(lambda: len(polls) == 1)
        fast_settings.update_runtime_settings({"watcher_poll_seconds": 0.02})
        await asyncio.to_thread(watcher.wake)
        await _until(lambda: len(polls) >= 2)
    finally:
        await watcher.stop()
