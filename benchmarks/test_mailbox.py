"""The busy benchmark inbox: size, look-alikes, long threads, determinism. Runs on in-memory Mocked Gmail ($0)."""

from datetime import UTC

from benchmarks.mailbox import FACTS, facts_ok, seed_busy
from server.services.mocked_gmail.clock import FrozenClock
from server.services.mocked_gmail.simulator import MockGmail


def build(seed=7):
    from datetime import datetime

    mock = MockGmail(
        user_email="me@example.test", user_name="Me", clock=FrozenClock(datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    )
    return mock, seed_busy(mock, seed)


def snapshot(mock):
    return sorted((m.subject, m.sender, m.internal_date.isoformat()) for m in mock.messages(""))


def test_size_and_promised_features():
    mock, info = build()
    assert 55 <= len(mock.messages("")) <= 90, len(mock.messages(""))
    assert facts_ok(mock) == []
    assert info["noise"] >= 25  # mostly noise
    subjects = " ".join(m.subject for m in mock.messages(""))
    for needle in (
        "Q4 invoice is overdue",
        "Lunch Thursday?",
        "Offsite venue quote",
        "Rent increase notice",
        "flight to Lisbon",
    ):
        assert needle in subjects


def test_demo_messages_are_still_there_and_planted_facts_are_findable():
    mock, _ = build()
    assert mock.messages("from:alice@acme.test subject:overdue")
    for fact, query in (
        ("flight_code", "QX7R2T"),
        ("rent_new", "rent increase"),
        ("venue_quote", "offsite venue"),
        ("vendor_invoice", "from:bob.stone@vendor.test"),
    ):
        assert mock.messages(query), fact
    assert FACTS["corrected_invoice"] in " ".join((m.text or "") for m in mock.messages("corrected"))


def test_deterministic_per_seed():
    a, _ = build(7)
    b, _ = build(7)
    assert snapshot(a) == snapshot(b)
