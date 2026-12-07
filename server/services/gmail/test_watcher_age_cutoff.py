"""The watcher's age cutoff must not call a mail "old" that it has never had a chance to see (review S2-04).

The loop sleeps a full interval after a poll ENDS, so "one interval before now" is the end of the previous poll. A mail
that arrived while that poll ran, or that Gmail had not indexed yet, used to fall before it and was marked seen
without being classified; so did every mail of the interval after a failed poll. The clock, Gmail and the classifier
are fakes; nothing here touches the network.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from . import important_email_watcher as iw
from .processing import ProcessedEmail
from .seen_store import GmailSeenStore

T0 = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
INTERVAL = 60.0


class World:
    """A real watcher wired to a fake clock, a fake mailbox (each mail has an `indexed_at`) and a recording classifier."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.now = T0 - timedelta(hours=1)
        self.mail: list[tuple[ProcessedEmail, datetime]] = []
        self.fetch_raises = False
        self.classified: list[str] = []
        world = self

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> FakeDatetime:
                value = world.now.astimezone(tz) if tz else world.now.replace(tzinfo=None)
                return cls(*value.timetuple()[:6], value.microsecond, tzinfo=value.tzinfo)

        async def classify(email: ProcessedEmail) -> str:
            world.classified.append(email.id)
            return f"summary of {email.id}"

        async def dispatch(summary: str, urgent: bool = True) -> None:
            return None

        def fetch(name: str, user_id: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
            if world.fetch_raises:
                raise RuntimeError("composio is down")
            assert arguments is not None
            after = int(arguments["query"].split("after:")[1])
            visible = [e for e, indexed in world.mail if indexed <= world.now and e.timestamp.timestamp() >= after]
            return {"visible": visible}

        monkeypatch.setattr(iw, "datetime", FakeDatetime)
        monkeypatch.setattr(iw, "classify_email_importance", classify)
        monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: "user")
        monkeypatch.setattr(iw, "execute_gmail_tool", fetch)
        monkeypatch.setattr(iw, "parse_gmail_fetch_response", lambda raw, **kwargs: (list(raw["visible"]), None))
        self.watcher = iw.ImportantEmailWatcher(
            poll_interval_seconds=INTERVAL, seen_store=GmailSeenStore(tmp_path / "seen.json")
        )
        monkeypatch.setattr(self.watcher, "_dispatch_summary", dispatch)

    def add_mail(self, mail_id: str, dated_s: float, indexed_s: float | None = None) -> None:
        dated = T0 + timedelta(seconds=dated_s)
        indexed = T0 + timedelta(seconds=dated_s if indexed_s is None else indexed_s)
        email = ProcessedEmail(
            id=mail_id,
            thread_id=None,
            query="q",
            subject=mail_id,
            sender="a@b.test",
            recipient="me@x.test",
            timestamp=dated,
            label_ids=[],
            clean_text="hello",
            has_attachments=False,
            attachment_count=0,
            attachment_filenames=[],
        )
        self.mail.append((email, indexed))

    async def poll(self, start_s: float, *, duration_s: float = 3.0) -> None:
        """One poll that starts at `start_s` and takes `duration_s` (the clock reads the end afterwards)."""
        self.now = T0 + timedelta(seconds=start_s)
        await self.watcher._poll_once()
        self.now = T0 + timedelta(seconds=start_s + duration_s)

    def is_dropped(self, mail_id: str) -> bool:
        return mail_id not in self.classified and self.watcher._seen_store.is_seen(mail_id)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(monkeypatch, tmp_path)


async def _warm_up(w: World) -> None:
    await w.poll(-120.0, duration_s=1.0)  # the first poll only records what is already there


async def test_a_mail_that_arrives_while_a_poll_runs_is_classified_by_the_next_poll(world: World) -> None:
    await _warm_up(world)
    world.add_mail("during", dated_s=1.0, indexed_s=1.5)  # searchable only after poll 1's query ran
    await world.poll(0.0)  # poll 1: T0 .. T0+3; its query ran at T0
    assert world.classified == []

    await world.poll(3.0 + INTERVAL)  # the loop sleeps an interval after poll 1 ENDED

    assert world.classified == ["during"]


async def test_a_mail_gmail_indexed_late_is_classified_too(world: World) -> None:
    await _warm_up(world)
    world.add_mail("late", dated_s=-4.0, indexed_s=2.0)  # dated before poll 1, searchable 2 s into it
    await world.poll(0.0)
    await world.poll(3.0 + INTERVAL)

    assert world.classified == ["late"]


async def test_mail_from_the_interval_after_a_failed_poll_is_not_lost(world: World) -> None:
    await _warm_up(world)
    await world.poll(0.0)  # poll 1 ok: T0 .. T0+3
    world.add_mail("in_the_gap", dated_s=23.0)  # arrives between poll 1's end and poll 2's start
    world.fetch_raises = True
    await world.poll(3.0 + INTERVAL)  # poll 2 fails
    world.fetch_raises = False

    await world.poll(3.0 + INTERVAL + 3.0 + INTERVAL)  # poll 3 recovers

    assert world.classified == ["in_the_gap"]


async def test_a_mail_that_is_really_old_is_still_skipped_without_a_look(world: World) -> None:
    """The cutoff still does its job: a mail dated well before the previous poll is not alerted."""
    await _warm_up(world)
    await world.poll(0.0)
    world.add_mail("stale", dated_s=-200.0, indexed_s=10.0)  # inside the query window, older than the last poll

    await world.poll(3.0 + INTERVAL)

    assert world.classified == []
    assert world.is_dropped("stale")
