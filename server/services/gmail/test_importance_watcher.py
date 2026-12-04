"""Watcher alerts carry the classifier's urgency into the inbox."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from server.services.conversation import inbox
from server.services.gmail import importance_watcher as iw
from server.services.gmail.importance_classifier import Importance
from server.services.gmail.processing import ProcessedEmail
from server.services.gmail.seen_store import GmailSeenStore


def _email(i: int) -> ProcessedEmail:
    return ProcessedEmail(
        id=f"m{i}", thread_id=None, query="q", subject=f"s{i}", sender="a@b.test", recipient="me@x.test",
        timestamp=datetime.now(timezone.utc), label_ids=[], clean_text="x", has_attachments=False,
        attachment_count=0, attachment_filenames=[],
    )


@pytest.fixture
def watcher(tmp_path):
    return iw.ImportantEmailWatcher(seen_store=GmailSeenStore(tmp_path / "seen.json"))


async def test_dispatch_defaults_to_urgent_and_passes_flag(watcher, monkeypatch):
    sent = []

    async def submit(event):
        sent.append(event)

    monkeypatch.setattr(inbox, "submit", submit)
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
