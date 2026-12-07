"""Watcher alerts carry the classifier's urgency into the event queue."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from server.services.conversation import event_queue
from server.services.gmail import important_email_watcher as iw
from server.services.gmail.importance_classifier import ClassificationError, Importance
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


# -- a mail the classifier could not decide on is tried again, not lost (review S2-03, S2-08, S2-02) -------------


class _Mailbox:
    """What the watcher sees on one poll: the mail Gmail returns, the queries sent, and what the classifier says."""

    def __init__(self) -> None:
        self.emails: list[ProcessedEmail] = []
        self.queries: list[str] = []
        self.calls: list[str] = []  # message ids the classifier was asked about
        self.fail: set[str] = set()
        self.dispatched: list[str] = []


def _recent(i: int, seconds_ago: float = 5.0) -> ProcessedEmail:
    return replace(_email(i), timestamp=datetime.now(UTC) - timedelta(seconds=seconds_ago))


@pytest.fixture
def mailbox(watcher, monkeypatch):
    box = _Mailbox()

    async def classify(email):
        box.calls.append(email.id)
        if email.id in box.fail:
            raise ClassificationError("the model is down")
        return Importance(f"summary of {email.id}", urgent=True)

    async def dispatch(summary, urgent=True):
        box.dispatched.append(str(summary))

    def fetch(name, user_id, arguments=None):
        box.queries.append(arguments["query"])
        return {}

    monkeypatch.setattr(iw, "classify_email_importance", classify)
    monkeypatch.setattr(watcher, "_dispatch_summary", dispatch)
    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: "u")
    monkeypatch.setattr(iw, "execute_gmail_tool", fetch)
    monkeypatch.setattr(iw, "parse_gmail_fetch_response", lambda *a, **k: (list(box.emails), None))
    watcher._has_seeded_initial_snapshot = True
    return box


async def test_a_failed_classification_is_retried_on_the_next_poll_and_then_surfaced(watcher, mailbox):
    mailbox.emails = [_recent(1)]
    mailbox.fail = {"m1"}
    await watcher._poll_once()
    assert mailbox.dispatched == []
    assert not watcher._seen_store.is_seen("m1")  # not marked seen: the next poll must look again

    mailbox.fail = set()  # the model is back
    await watcher._poll_once()
    assert mailbox.dispatched == ["summary of m1"]
    assert watcher._seen_store.is_seen("m1")

    await watcher._poll_once()
    assert mailbox.calls == ["m1", "m1"]  # asked twice in all: the third poll leaves the seen mail alone


async def test_a_retried_mail_is_not_dropped_for_being_older_than_the_last_poll(watcher, mailbox):
    """Without the bypass the age filter would mark the mail seen on the next poll without ever classifying it."""

    mailbox.emails = [_recent(1)]
    mailbox.fail = {"m1"}
    await watcher._poll_once()
    mailbox.fail = set()
    await watcher._poll_once()  # its timestamp is now before the previous poll: it would count as aged

    assert mailbox.dispatched == ["summary of m1"]


async def test_one_failing_mail_does_not_hold_back_the_others(watcher, mailbox):
    mailbox.emails = [_recent(1, 20), _recent(2, 10)]
    mailbox.fail = {"m1"}
    await watcher._poll_once()

    assert mailbox.dispatched == ["summary of m2"]
    assert watcher._seen_store.is_seen("m2")
    assert not watcher._seen_store.is_seen("m1")


async def test_a_mail_that_never_classifies_is_given_up_after_the_attempt_limit(watcher, mailbox):
    mailbox.emails = [_recent(1)]
    mailbox.fail = {"m1"}
    for _ in range(iw.MAX_CLASSIFY_ATTEMPTS):
        assert not watcher._seen_store.is_seen("m1")
        await watcher._poll_once()

    assert watcher._seen_store.is_seen("m1")  # marked seen at the limit, so it costs no more calls
    await watcher._poll_once()
    assert mailbox.calls == ["m1"] * iw.MAX_CLASSIFY_ATTEMPTS
    assert mailbox.dispatched == []
    assert "m1" not in watcher._classify_attempts


async def test_the_retry_count_forgets_mail_that_left_the_lookback_window(watcher, mailbox):
    mailbox.emails = [_recent(1)]
    mailbox.fail = {"m1"}
    await watcher._poll_once()
    assert watcher._classify_attempts == {"m1": 1}

    mailbox.emails = [_recent(2)]  # m1 is no longer returned by the query
    await watcher._poll_once()
    assert "m1" not in watcher._classify_attempts


async def test_a_backend_switch_forgets_pending_retries(watcher, mailbox):
    mailbox.emails = [_recent(1)]
    mailbox.fail = {"m1"}
    await watcher._poll_once()
    assert watcher._classify_attempts

    watcher.on_backend_changed()
    assert watcher._classify_attempts == {}


def _after(query: str) -> int:
    match = re.search(r"after:(\d+)", query)
    assert match, query
    return int(match.group(1))


async def test_the_query_window_covers_at_least_one_poll_interval(tmp_path, mailbox, monkeypatch):
    """A 30 minute interval with the 10 minute lookback would skip 20 minutes of mail between two polls."""

    slow = iw.ImportantEmailWatcher(poll_interval_seconds=1800, seen_store=GmailSeenStore(tmp_path / "slow.json"))
    slow._has_seeded_initial_snapshot = True
    mailbox.emails = []
    started = datetime.now(UTC).timestamp()
    await slow._poll_once()

    window = started - _after(mailbox.queries[-1])
    assert window >= 1800 + iw.LOOKBACK_MARGIN_SECONDS - 2


async def test_a_short_interval_keeps_the_configured_lookback(watcher, mailbox):
    assert watcher._poll_interval == 60.0
    mailbox.emails = []
    started = datetime.now(UTC).timestamp()
    await watcher._poll_once()

    window = started - _after(mailbox.queries[-1])
    assert 10 * 60 - 2 <= window <= 10 * 60 + 2


async def test_the_watcher_says_once_that_gmail_is_not_connected(watcher, monkeypatch):
    messages: list[str] = []
    monkeypatch.setattr(iw, "logger", SimpleNamespace(warning=lambda msg, **kw: messages.append(msg), debug=print))
    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: None)

    await watcher._poll_once()
    await watcher._poll_once()
    assert len(messages) == 1 and "not connected" in messages[0]  # a warning, but not one per poll

    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: "u")
    monkeypatch.setattr(iw, "execute_gmail_tool", lambda *a, **k: {})
    monkeypatch.setattr(iw, "parse_gmail_fetch_response", lambda *a, **k: ([], None))
    await watcher._poll_once()  # connected again ...
    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: None)
    await watcher._poll_once()  # ... and disconnected again: worth saying again
    assert len(messages) == 2
