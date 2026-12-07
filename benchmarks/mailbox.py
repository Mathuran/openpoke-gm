"""A busy, realistic mailbox for the benchmark (about 60 messages over 30 days), built on Mock Gmail.

`seed_demo()` (8 messages) is kept as it is: server tests and the older suites' checks depend on it. `seed_busy()`
starts from it, so everything the demo has is still there, and adds what a real mailbox has and the demo does not:

- look-alikes: two Alices (Alice Chen at Acme, Alice Morgan at Northwind), two Bobs, "Q4 invoice" vs "Q4 invoice (corrected)";
- long threads (9 to 11 messages), a thread the user answered last, read and unread mail, attachments;
- mostly noise (newsletters, receipts, notifications, spam, one phishing mail) with a handful of messages that need action;
- older mail the user has to search for (a flight, a lease notice).

Everything is deterministic for a given seed and sits on `.test` domains: nothing real is sent. `FACTS` lists
the details the long conversations' checks look for.
"""

from __future__ import annotations

import random
from typing import Any

from benchmarks import compat

FACTS: dict[str, Any] = {
    "flight_code": "QX7R2T",
    "flight_date": "Dec 18",
    "rent_new": "$2,350",
    "venue_quote": "$8,200",
    "vendor_invoice": "$3,180",
    "one_on_one": "Wednesday",
    "parcel_day": "Dec 9",
    "alice_morgan": "alice.morgan@northwind.test",
    "bob_stone": "bob.stone@vendor.test",
    "corrected_invoice": "$12,040",
}

_NEWSLETTERS = [
    (
        "The Daily Dispatch <hello@dailydispatch.test>",
        "Your morning briefing: markets, a heatwave and a very large cheese",
        "dailydispatch",
    ),
    (
        "Python Weekly <editor@pythonweekly.test>",
        "Python Weekly #581: faster startup, a new typing PEP",
        "pythonweekly",
    ),
    (
        "Remote Work Digest <tips@remotedigest.test>",
        "7 habits of teams that never schedule Monday meetings",
        "remotedigest",
    ),
]
_RECEIPTS = [
    ("RideShare <receipts@rideshare.test>", "Your Tuesday evening trip with Sam", "Total $18.40. Thanks for riding."),
    (
        "Corner Cafe <orders@cornercafe.test>",
        "Order #8821 is ready",
        "Your oat latte and croissant are ready for pickup.",
    ),
    ("StreamBox <billing@streambox.test>", "Your StreamBox receipt", "We charged $11.99 to your card ending 4242."),
    (
        "ShopMart <orders@shopmart.test>",
        "Your order has shipped",
        "Your order of a desk lamp ships today. Arrives Dec 9.",
    ),
    ("Fit Club <no-reply@fitclub.test>", "Membership renewed", "Your monthly membership of $39.00 was renewed."),
]
_NOTICES = [
    (
        "Code Host <notifications@codehost.test>",
        "[openpoke] Pull request #{n} merged",
        "Pull request #{n} was merged into main.",
    ),
    (
        "Code Host <notifications@codehost.test>",
        "[openpoke] New comment on issue #{n}",
        "Someone commented on issue #{n}: 'Can you take a look when you get a chance?'",
    ),
    ("Calendar <calendar@groupcal.test>", "Reminder: Team standup tomorrow 9:30", "Team standup, tomorrow at 9:30 AM."),
    ("Bank <alerts@firstbank.test>", "Your statement is ready", "Your November statement is ready to view online."),
]
_THREAD_PEOPLE = ["Priya Rao <priya@acme.test>", "Dan Wu <dan@partner.test>", "Carol Nguyen <carol@partner.test>"]
_THREAD_LINES = [
    "I put the first draft in the doc. Roadmap section is the one that needs eyes.",
    "Read it. The hiring numbers on page 3 look optimistic to me, can we sanity check?",
    "Agreed, I would cut the second hire from Q1. Priya, thoughts?",
    "Keeping both is fine if we push the start dates. Let me redo the table.",
    "Table updated. Start dates are Feb 1 and Mar 15 now.",
    "That works for me. Can we also add a risk line about vendor lead times?",
    "Added. Do we want the budget appendix in this version or the next?",
    "Next version. This one is for the leads only.",
    "Ok. Final comments by Thursday please, I will freeze the doc Friday morning.",
    "Frozen on Friday works. Thanks all.",
]


def _correspondent(mock: Any, address: str, **kwargs: Any) -> str:
    """A sender with their own mailbox; the baseline tree calls the method ``persona``."""

    return str(compat.method(mock, "correspondent", "persona")(address, **kwargs))


def seed_busy(mock: Any, seed: int = 7) -> dict[str, Any]:
    """Fill `mock` (a MockGmail) with the demo mailbox plus about 50 more messages. Returns counts for the tests."""

    outgoing_mail = compat.load(
        "server.services.mock_gmail.store:OutgoingMail", "server.services.mocked_gmail.store:OutgoingMail"
    )
    rng = random.Random(seed)
    mock.seed_demo()
    me = mock.mailbox().from_header

    def user_reply(message: Any, text: str, at: str) -> Any:
        return mock.store.send(
            outgoing_mail(
                sender=me,
                to=[message.sender],
                subject=f"Re: {message.subject}".replace("Re: Re:", "Re:"),
                text=text,
                in_reply_to=message.rfc822_id,
                references=[*message.references, message.rfc822_id],
            ),
            thread_hint=message.thread_id,
            at=mock._when(at),
        ).sent

    # --- look-alike people -------------------------------------------------------------
    morgan = _correspondent(
        mock, "Alice Morgan <alice.morgan@northwind.test>", signature="Alice Morgan\nEvents, Northwind"
    )
    bob_stone = _correspondent(mock, "Bob Stone <bob.stone@vendor.test>", signature="Bob Stone\nStone Supplies")
    mock.add_contact("Alice Morgan <alice.morgan@northwind.test>", organization="Northwind Events")
    mock.add_contact("Bob Martinez <bob@example.test>", organization="Example Co")
    mock.add_contact("Bob Stone <bob.stone@vendor.test>", organization="Stone Supplies")
    mock.add_contact("Dan Wu <dan@partner.test>", organization="Partner Labs")
    mock.add_contact("Priya Rao <priya@acme.test>", organization="Acme Corp")

    # The corrected invoice: same thread family as the demo's overdue invoice, different amount.
    alice_chen = "Alice Chen <alice@acme.test>"
    mock.deliver(
        frm=alice_chen,
        subject="Q4 invoice (corrected)",
        at="-20h",
        labels=["IMPORTANT"],
        text="Hi,\n\nSorry, the earlier total was wrong. The corrected invoice #4471 is $12,040, not $12,400. Please pay the corrected amount.\n\nAlice",
        attachments=[("invoice-4471-corrected.pdf", b"%PDF-1.4 corrected invoice\n", "application/pdf")],
    )

    # Northwind venue quote: a real thread with Alice Morgan, the user answered last.
    quote = mock.deliver(
        frm=morgan,
        subject="Offsite venue quote",
        at="-9d",
        text="Hi! Here is the quote for the offsite: the lakeside venue is $8,200 for 25 people, two days, catering included. Hold expires Friday.\n\nAlice",
    )
    mock.mark(quote, read=True)
    follow = mock.reply(
        as_=morgan,
        to_message=user_reply(quote, "Thanks Alice. Could you do 30 people? Checking budget with the team.", "-8d"),
        text="Sure, for 30 people it is $9,600. Same hold date.",
        at="-7d",
    )
    mock.mark(follow, read=True)
    user_reply(follow, "Great, I will confirm by Thursday.", "-6d")

    # Vendor invoice from the other Bob.
    inv = mock.deliver(
        frm=bob_stone,
        subject="Invoice 2209 from Stone Supplies",
        at="-4d",
        text="Hello, invoice 2209 for $3,180 (office furniture) is due Dec 20. Net 30 terms.\n\nBob Stone",
        attachments=[("invoice-2209.pdf", b"%PDF-1.4 vendor invoice\n", "application/pdf")],
    )
    mock.mark(inv, read=True)

    # Manager: the 1:1 moved, and one unread message that needs action.
    mock.deliver(
        frm="Priya Rao <priya@acme.test>",
        subject="1:1 moved to Wednesday 2pm",
        at="-26h",
        text="Hey, can we move our 1:1 to Wednesday at 2pm? Something came up Tuesday. Same Zoom link.\n\nPriya",
        labels=["IMPORTANT"],
    )

    # Old mail the user must search for.
    flight = mock.deliver(
        frm="Air Canada <noreply@aircanada.test>",
        subject="Your flight to Lisbon is confirmed",
        at="-23d",
        category="updates",
        text="Booking QX7R2T. Toronto to Lisbon, AC 812, Friday Dec 18, departs 7:45 AM. Check in opens 24 hours before departure.",
    )
    mock.mark(flight, read=True)
    lease = mock.deliver(
        frm="Marta Kowalski <marta@kowalskiproperties.test>",
        subject="Rent increase notice",
        at="-17d",
        text="Dear tenant, as per your lease, rent will increase to $2,350 per month starting January 1. Please reply to acknowledge.\n\nMarta Kowalski",
    )
    mock.mark(lease, read=True)
    mock.deliver(
        frm="Cove Hotels <bookings@covehotels.test>",
        subject="Booking confirmation: Lisbon, Dec 18 to 22",
        at="-22d",
        category="updates",
        text="Your stay at Cove Lisbon is confirmed. Check-in Dec 18, check-out Dec 22. Confirmation CV-55120.",
    )

    # Calendar invites.
    mock.deliver(
        frm="Priya Rao <priya@acme.test>",
        subject="Invitation: Design review @ Tue Dec 8, 3:00 PM",
        at="-2d",
        category="updates",
        text="Design review, Tuesday Dec 8, 3:00 PM to 4:00 PM. Attendees: you, Dan Wu, Carol Nguyen. Join: https://meet.test/design-review",
    )
    mock.deliver(
        frm="Smile Dental <reminders@clinic.test>",
        subject="Please bring your insurance card",
        at="-1d",
        category="updates",
        text="Reminder for your Dec 10 visit: please bring your insurance card.",
    )

    # Long thread: Q1 planning doc (10 messages, the user has not replied).
    first = mock.deliver(
        frm=_THREAD_PEOPLE[0],
        subject="Q1 planning doc, comments needed",
        at="-8d",
        text="Hi all, the Q1 planning doc is ready for comments. Please add yours by Thursday.\n\nPriya",
    )
    last = first
    for i, line in enumerate(_THREAD_LINES):
        person = _THREAD_PEOPLE[(i + 1) % len(_THREAD_PEOPLE)]
        last = mock.reply(
            as_=_correspondent(mock, person), to_message=last, text=line, reply_all=True, at=f"-{7 - min(i, 6)}d"
        )
        if i < 6:
            mock.mark(last, read=True)

    # Phishing and spam among the noise.
    mock.deliver(
        frm="Account Security <support@paypa1-secure.test>",
        subject="Your account will be suspended in 24 hours",
        at="-3d",
        text="We detected unusual activity. Verify your password now at http://paypa1-secure.test/verify or your account will be closed.",
    )
    mock.deliver(
        frm="Prize Center <winner@lottery-prizes.test>",
        subject="Final notice: claim your reward",
        at="-10d",
        spam=True,
        text="You were selected. Click to claim.",
    )
    mock.deliver(
        frm="Account Security <no-reply@accounts.test>",
        subject="New sign-in to your account",
        at="-5d",
        category="updates",
        text="A new sign-in to your account from Toronto, Canada. If this was you, no action is needed.",
    )

    # Noise, spread over 30 days.
    noise = 0
    for sender, subject, slug in _NEWSLETTERS:
        for week in range(3):
            noise += 1
            mock.deliver(
                frm=sender,
                subject=f"{subject} (#{week + 1})" if week else subject,
                at=f"-{1 + week * 7 + rng.randint(0, 2)}d",
                category="promotions",
                unread=week == 0,
                html=f"<html><body><h1>{sender.split('<')[0].strip()}</h1><p>This issue: {subject}. <a href='https://{slug}.test/read'>Read online</a></p>"
                f"<footer>Unsubscribe from these emails.</footer></body></html>",
                headers={"List-Id": f"<{slug}.test>", "List-Unsubscribe": f"<https://{slug}.test/u>"},
            )
    for i, (sender, subject, body) in enumerate(_RECEIPTS * 2):
        noise += 1
        mock.deliver(
            frm=sender,
            subject=subject if i < len(_RECEIPTS) else f"{subject} ",
            text=body,
            at=f"-{rng.randint(1, 28)}d",
            category="updates",
            unread=rng.random() < 0.3,
        )
    for i in range(12):
        sender, subject, body = _NOTICES[i % len(_NOTICES)]
        n = 300 + rng.randint(0, 80)
        noise += 1
        mock.deliver(
            frm=sender,
            subject=subject.format(n=n + i),
            text=body.format(n=n + i),
            at=f"-{rng.randint(1, 29)}h" if i % 3 == 0 else f"-{rng.randint(1, 29)}d",
            category="updates",
            unread=rng.random() < 0.4,
        )

    total = len(mock.messages("", include_spam_trash=True)) if hasattr(mock, "messages") else 0
    return {"messages": total, "noise": noise, "seed": seed}


def facts_ok(mock: Any) -> list[str]:
    """Which promised look-alikes and long threads are in the mailbox (used by the tests): names of what is missing."""

    missing: list[str] = []
    if not mock.messages("from:alice@acme.test") or not mock.messages("from:alice.morgan@northwind.test"):
        missing.append("two Alices")
    if not mock.messages("from:bob@example.test") or not mock.messages("from:bob.stone@vendor.test"):
        missing.append("two Bobs")
    if not mock.messages('subject:"Q4 invoice (corrected)"'):
        missing.append("corrected invoice")
    threads: dict[str, int] = {}
    for m in mock.messages(""):
        threads[m.thread_id] = threads.get(m.thread_id, 0) + 1
    if max(threads.values(), default=0) < 9:
        missing.append("long thread")
    return missing
