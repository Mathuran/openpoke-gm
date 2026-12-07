"""Gmail search semantics of the mock query engine."""

from __future__ import annotations

import pytest

from server.services.mock_gmail import MockGmail


@pytest.fixture
def seeded(mock_gmail: MockGmail) -> dict:
    mock = mock_gmail
    alice = mock.correspondent("Alice Chen <alice@acme.test>")
    ids = {}
    ids["invoice"] = mock.deliver(
        frm=alice,
        subject="Q4 invoice overdue",
        text="Invoice #4471 is overdue.",
        attachments=[("invoice-4471.pdf", b"%PDF", "application/pdf")],
        labels=["IMPORTANT", "Finance"],
        at="-3d",
    ).id
    ids["lunch"] = mock.deliver(
        frm="Bob <bob@example.test>", subject="Lunch Thursday?", text="Ramen at noon?", at="-2h"
    ).id
    ids["news"] = mock.deliver(
        frm="news@weeklybyte.test",
        subject="Weekly Byte",
        html="<p>Python <b>tips</b> inside</p>",
        category="promotions",
        unread=False,
        at="-40d",
    ).id
    ids["spam"] = mock.deliver(frm="winner@prizes.test", subject="You won", text="claim now", spam=True, at="-1h").id
    trashed = mock.deliver(frm="bob@example.test", subject="Old lunch plan", text="never mind", at="-5d")
    mock.mark(trashed, trash=True)
    ids["trash"] = trashed.id
    ids["starred"] = mock.deliver(frm="carol@partner.test", subject="Contract draft v2", text="See terms", at="-1d").id
    mock.mark(ids["starred"], starred=True, read=True)
    return ids


def _search(mock: MockGmail, query: str, **kwargs) -> set:
    from server.services.mock_gmail.query import search

    return {m.id for m in search(mock.mailbox(), query, now=mock.clock.now(), **kwargs)}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("from:alice", {"invoice"}),
        ("from:acme.test", {"invoice"}),
        ("from:(alice OR bob)", {"invoice", "lunch"}),
        ("{from:alice from:carol}", {"invoice", "starred"}),
        ("subject:lunch", {"lunch"}),
        ('"is overdue"', {"invoice"}),
        ("overdue", {"invoice"}),
        ("overdu", set()),  # Gmail matches whole words, not prefixes
        ("tips", {"news"}),  # HTML-only bodies are searchable
        ("has:attachment", {"invoice"}),
        ("filename:pdf", {"invoice"}),
        ("is:important", {"invoice"}),
        ("is:starred", {"starred"}),
        ("is:unread", {"invoice", "lunch"}),
        ("is:read", {"news", "starred"}),
        ("label:finance", {"invoice"}),
        ("category:promotions", {"news"}),
        ("category:primary -from:alice", {"lunch", "starred"}),
        ("in:spam", {"spam"}),
        ("in:trash", {"trash"}),
        ("newer_than:2d", {"lunch", "starred"}),
        ("older_than:1m", {"news"}),  # m = months, as in Gmail
        ("newer_than:10m", {"invoice", "lunch", "news", "starred"}),  # NOT ten minutes
        ("after:2026/11/30", {"lunch", "starred"}),
        ("before:2026/11/29", {"invoice", "news"}),
        ("lunch OR contract", {"lunch", "starred"}),
        ("-label:inbox", set()),
        ("unknownop:value", set()),
    ],
)
def test_query(mock_gmail: MockGmail, seeded: dict, query: str, expected: set) -> None:
    assert _search(mock_gmail, query) == {seeded[k] for k in expected}


def test_after_epoch_seconds(mock_gmail: MockGmail, seeded: dict) -> None:
    """The watcher's query form: label:INBOX after:<unix seconds>."""

    from datetime import timedelta

    cutoff = int((mock_gmail.clock.now() - timedelta(hours=3)).timestamp())
    assert _search(mock_gmail, f"label:INBOX after:{cutoff}") == {seeded["lunch"]}


def test_spam_and_trash_hidden_unless_requested(mock_gmail: MockGmail, seeded: dict) -> None:
    everything = _search(mock_gmail, "")
    assert seeded["spam"] not in everything and seeded["trash"] not in everything
    with_all = _search(mock_gmail, "", include_spam_trash=True)
    assert {seeded["spam"], seeded["trash"]} <= with_all
    assert {seeded["spam"], seeded["trash"]} <= _search(mock_gmail, "in:anywhere")


def test_label_ids_filter_is_and(mock_gmail: MockGmail, seeded: dict) -> None:
    assert _search(mock_gmail, "", label_ids=["INBOX", "IMPORTANT"]) == {seeded["invoice"]}


def test_results_are_newest_first(mock_gmail: MockGmail, seeded: dict) -> None:
    from server.services.mock_gmail.query import search

    dates = [m.internal_date for m in search(mock_gmail.mailbox(), "", now=mock_gmail.clock.now())]
    assert dates == sorted(dates, reverse=True)
