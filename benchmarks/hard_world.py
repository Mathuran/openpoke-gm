"""The scripted world behind the hard routing set: who the user deals with, what each errand was, what happened.

Nothing here is shown to OpenPoke directly. ``specs()`` yields one spec per execution agent: a vague name
("Email to Nadia", "Nadia follow-up"), the user's own messages, and the mail that arrives between them. The
``hard_build`` suite plays each spec through the real interaction and execution agents, so the logs and agent cards are
whatever a real run writes. Questions are written later by another model from ``asks`` alone (what happened, never
the name or the card); ``gist`` is the one line the ambiguity check compares questions against.

Groups (``group``):
  single     the person has one agent in the core
  twin       two agents for the same person, different errands
  lookalike  two agents for the same person whose first request is nearly the same; they differ later
  replaced   an older agent (``stale``: last used 3 to 6 weeks ago) and the newer one that took the errand over
  filler     generated agents that make the directory bigger (never asked about)

The first ``CORE`` specs are the hand-written core; sizes are nested prefixes (40, 100, 200), so every size has the
same questions and a larger directory only adds agents.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SIZES = (40, 100, 200)
CORE = 40


@dataclass(frozen=True)
class Person:
    first: str
    last: str
    org: str

    @property
    def email(self) -> str:
        return f"{self.first.lower()}@{self.org}.test"

    @property
    def sender(self) -> str:
        return f"{self.first} {self.last} <{self.email}>"


@dataclass(frozen=True)
class Mail:
    subject: str
    text: str


@dataclass(frozen=True)
class Step:
    """One user message, ``day`` days ago, after ``mail`` arrived from the person."""

    day: int
    say: str
    mail: tuple[Mail, ...] = ()


@dataclass(frozen=True)
class Ask:
    """Something that happened in ``step`` (index into the spec's steps) that the user later asks about."""

    step: int
    happened: str


@dataclass(frozen=True)
class Spec:
    name: str
    person: Person
    group: str
    gist: str
    steps: tuple[Step, ...]
    asks: tuple[Ask, ...] = ()
    stale: bool = False
    pair: str = ""  # shared by the agents of one twin, lookalike or replaced pair

    @property
    def age_days(self) -> int:
        return self.steps[-1].day

    def depth(self, ask: Ask) -> str:
        """Where the asked-about event sits: the first request and the latest result are on the agent card."""

        if ask.step == 0:
            return "first_request"
        return "latest_result" if ask.step == len(self.steps) - 1 else "buried"


def _p(first: str, last: str, org: str) -> Person:
    return Person(first, last, org)


def _m(subject: str, text: str) -> Mail:
    return Mail(subject, text)


@dataclass
class _Core:
    specs: list[Spec] = field(default_factory=list)

    def add(
        self, name: str, person: Person, group: str, gist: str, steps: list[Step], asks: list[Ask], **kw: Any
    ) -> None:
        self.specs.append(Spec(name, person, group, gist, tuple(steps), tuple(asks), **kw))


def _routine(day: int, person: Person, subject: str, text: str) -> Step:
    """A later check that finds only small talk: it becomes the latest result on the card."""

    return Step(day, f"anything new from {person.first.lower()}?", (_m(subject, text),))


def core_specs() -> list[Spec]:
    c = _Core()

    # --- singles -------------------------------------------------------------------------------------
    tomasz = _p("Tomasz", "Wrona", "wronaroofing")
    c.add(
        "Email to Tomasz",
        tomasz,
        "single",
        "Roof leak over the stock room: Tomasz quoted the repair and said the flashing has to be replaced too.",
        [
            Step(
                11,
                "tomasz was supposed to send a quote for the roof, can you find it",
                (
                    _m(
                        "Quote for the roof repair",
                        "Hi, as promised: patching the leak over the stock room is $1,450 including materials. I can start the week of the 20th. Tomasz",
                    ),
                ),
            ),
            Step(8, "ask him if that includes the gutter. just draft it, i'll look", ()),
            Step(
                5,
                "did tomasz answer about the gutter",
                (
                    _m(
                        "Re: Quote for the roof repair",
                        "The gutter is fine, but when I was up there I saw the flashing around the vent is cracked. That has to be replaced too or it will leak again: add $380. Tomasz",
                    ),
                ),
            ),
            _routine(
                2,
                tomasz,
                "Out next Monday",
                "Just a heads-up that I am off next Monday for a family thing. Back Tuesday. Tomasz",
            ),
        ],
        [
            Ask(
                2,
                "The roofer looked at the roof and found a second thing that needs replacing, at extra cost. You want to know what the extra part was and how much it adds.",
            )
        ],
    )
    ingrid = _p("Ingrid", "Solheim", "fjordtravel")
    c.add(
        "Ingrid thread",
        ingrid,
        "single",
        "Group flights to Lisbon for the sales kickoff: the airline moved the return leg and Ingrid offered two alternatives.",
        [
            Step(
                9,
                "ingrid emailed about our lisbon flights i think, what does she want",
                (
                    _m(
                        "Schedule change on your Lisbon group booking",
                        "The airline has moved your return flight from Sunday evening to Sunday 6:10 in the morning. I can rebook the group on the Saturday evening flight at no charge, or the Monday morning one for $45 per person. Let me know by Thursday. Ingrid",
                    ),
                ),
            ),
            Step(7, "draft a reply saying we take the saturday evening one", ()),
            Step(
                3,
                "check if ingrid confirmed",
                (
                    _m(
                        "Re: Schedule change on your Lisbon group booking",
                        "Done, all 14 of you are on the Saturday evening flight. New tickets go out tomorrow. Two people lose their window seats, sorry. Ingrid",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "Your travel agent rebooked the group after the airline changed a flight. You want to know whether everyone actually got moved and whether anything was lost in the change.",
            )
        ],
    )
    dev = _p("Dev", "Malhotra", "malhotralegal")
    c.add(
        "Reply to Dev",
        dev,
        "single",
        "NDA with a supplier: Dev sent a marked-up draft and objected to the five-year confidentiality term.",
        [
            Step(
                13,
                "dev sent back the nda, what did he change",
                (
                    _m(
                        "NDA redline",
                        "Attached is my markup. Main points: I cut the confidentiality term from five years to two, removed the non-solicit, and added that either side can terminate with 30 days notice. Dev",
                    ),
                ),
            ),
            Step(10, "tell dev two years is fine but we need the non-solicit back in. draft please", ()),
            Step(
                6,
                "has dev replied",
                (
                    _m(
                        "Re: NDA redline",
                        "I can live with a non-solicit if it is limited to 12 months and only covers engineers. Sending a clean copy for signature once you agree. Dev",
                    ),
                ),
            ),
            _routine(
                1,
                dev,
                "Invoice for November",
                "My November invoice is attached, same hours as last month. No rush. Dev",
            ),
        ],
        [
            Ask(
                2,
                "Your lawyer pushed back on a clause you wanted restored in an agreement and proposed a narrower version. You want to know what limits he put on it.",
            )
        ],
    )
    odile = _p("Odile", "Marchetti", "lumenstudio")
    c.add(
        "Check with Odile",
        odile,
        "single",
        "Team headshots: Odile proposed a shoot day and needs a room with a window; two people cannot make it.",
        [
            Step(
                7,
                "odile is doing the team photos, see what she needs from us",
                (
                    _m(
                        "Headshot day",
                        "I can come on the 14th from 9 to 1. I need a room with a north-facing window and about 10 minutes per person. Please send me a list of names in the order you want them. Odile",
                    ),
                ),
            ),
            Step(4, "let her know sam and jordan are away that day, ask if she can do them another time. draft it", ()),
            Step(
                2,
                "what did odile say",
                (
                    _m(
                        "Re: Headshot day",
                        "No problem, I can shoot the two of them at my studio on the 21st, any time after 3. No extra charge. Odile",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "Two people could not attend the photo session and the photographer offered another arrangement for them. You want to know when and where that is.",
            )
        ],
    )

    # --- twins: same person, different errands ---------------------------------------------------------
    nadia = _p("Nadia", "Farouk", "brightlineprint")
    c.add(
        "Email to Nadia",
        nadia,
        "twin",
        "Printing invoice for the brochure run: the total was wrong (rush rate charged by mistake) and Nadia sent a corrected invoice.",
        [
            Step(
                12,
                "nadia sent over an invoice, can you see what she's charging us",
                (
                    _m(
                        "Invoice 2291 for the brochure run",
                        "Invoice 2291 attached: 3,000 brochures, total $4,860, due in 30 days. Nadia",
                    ),
                ),
            ),
            Step(10, "that's too much, we agreed on 4,320. draft a reply asking her to correct it", ()),
            Step(
                6,
                "did nadia reply?",
                (
                    _m(
                        "Re: Invoice 2291 for the brochure run",
                        "You are right, I charged the rush rate by mistake. Corrected invoice attached, total $4,320. Sorry about that. Nadia",
                    ),
                ),
            ),
            _routine(
                2,
                nadia,
                "Holiday hours",
                "We are closed from the 24th to the 2nd. Orders placed before the 18th ship before the break. Nadia",
            ),
        ],
        [
            Ask(
                2,
                "A bill from your printer had the wrong total and you asked for it to be corrected. You want to know whether she ever fixed the amount.",
            ),
            Ask(
                0, "Your printer billed you for a brochure job. You want to be reminded what the bill originally said."
            ),
        ],
        pair="nadia",
    )
    c.add(
        "Nadia follow-up",
        nadia,
        "twin",
        "Cover paper for the annual report: you chose the recycled stock, it was out of stock and Nadia offered the matte at the same price.",
        [
            Step(
                9,
                "nadia mentioned some paper samples for the report covers, what are the options",
                (
                    _m(
                        "Cover stock samples",
                        "I am sending three samples for the annual report covers: matte 300gsm, linen and recycled. Linen adds 12 percent and takes a week longer. Nadia",
                    ),
                ),
            ),
            Step(5, "tell her we'll go with the recycled one. draft it", ()),
            Step(
                3,
                "check if nadia confirmed the covers",
                (
                    _m(
                        "Re: Cover stock samples",
                        "Bad news: the recycled stock is out until the 19th. I can substitute the matte at the same price if you need it sooner. Nadia",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "You picked a paper for some report covers and your printer came back saying it was unavailable. You want to know what she offered instead.",
            ),
        ],
        pair="nadia",
    )
    callum = _p("Callum", "Reyes", "harborevents")
    c.add(
        "Callum thread",
        callum,
        "twin",
        "Offsite venue: Callum is holding the loft for the 12th but only until Wednesday, and needs a deposit to keep it.",
        [
            Step(
                10,
                "callum had a venue for the offsite, can you check what he's holding for us",
                (
                    _m(
                        "Loft hold for your offsite",
                        "I have the harbour loft pencilled in for the 12th, 9 to 5, up to 40 people. I can hold it until Wednesday; after that I need a $600 deposit to keep it. Callum",
                    ),
                ),
            ),
            Step(8, "draft a note asking if the deposit is refundable", ()),
            Step(
                6,
                "any answer from callum",
                (
                    _m(
                        "Re: Loft hold for your offsite",
                        "Fully refundable up to ten days before, half after that. Callum",
                    ),
                ),
            ),
            _routine(
                3,
                callum,
                "New spring menu",
                "Our caterer has a new spring menu if you want to look. Brochure attached. Callum",
            ),
        ],
        [
            Ask(
                2,
                "You asked the venue contact whether the money you put down to keep a space could be returned. You want to know what the terms were.",
            ),
            Ask(
                0,
                "The venue contact was keeping a space for your offsite for a limited time. You want to know how long he said he could keep it.",
            ),
        ],
        pair="callum",
    )
    c.add(
        "Message for Callum",
        callum,
        "twin",
        "AV equipment for the all-hands: the projector needs an older adapter and Callum can lend two wireless microphones.",
        [
            Step(
                6,
                "ask callum what av gear they have for the all-hands. see if he already sent something",
                (
                    _m(
                        "AV for the all-hands",
                        "The room has a ceiling projector, but it only takes VGA, so bring an adapter or borrow ours for $15. I can lend you two wireless microphones free of charge. Callum",
                    ),
                ),
            ),
            Step(4, "draft a reply: we'll borrow the adapter and both mics, and ask about a clicker", ()),
            Step(
                2,
                "did callum get back about the clicker",
                (
                    _m(
                        "Re: AV for the all-hands",
                        "No clicker here, sorry, we lost ours. Everything else is set aside with your name on it. Callum",
                    ),
                ),
            ),
        ],
        [
            Ask(
                0,
                "The venue contact told you there was a catch with connecting a laptop to the screen in the meeting room. You want to know what the catch was.",
            ),
            Ask(
                2,
                "You asked the venue contact for one more small presentation gadget. You want to know whether they had one.",
            ),
        ],
        pair="callum",
    )
    mirela = _p("Mirela", "Popescu", "popescuaccounting")
    c.add(
        "Mirela follow-up",
        mirela,
        "twin",
        "Quarterly expense filing: Mirela is missing three receipts (taxi, hotel, software) and the filing is due on the 15th.",
        [
            Step(
                12,
                "mirela needs something for the quarterly filing, find out what",
                (
                    _m(
                        "Missing receipts for the Q3 filing",
                        "I am still missing three receipts: the taxi on the 4th ($62), the hotel in Leeds ($410) and the design software renewal ($299). I need them by the 15th to file on time. Mirela",
                    ),
                ),
            ),
            Step(9, "draft a reply saying the hotel one is attached and the other two are coming", ()),
            Step(
                5,
                "has mirela written back",
                (
                    _m(
                        "Re: Missing receipts for the Q3 filing",
                        "Got the hotel one, thanks. I can file without the taxi receipt if you sign a declaration, but I do need the software one. Mirela",
                    ),
                ),
            ),
            _routine(1, mirela, "Office closed Friday", "We are closed this Friday for training. Back Monday. Mirela"),
        ],
        [
            Ask(
                2,
                "Your accountant said one of the missing expense documents could be skipped if you did something else instead. You want to know what she needs you to do.",
            ),
        ],
        pair="mirela",
    )
    c.add(
        "Email Mirela Popescu",
        mirela,
        "twin",
        "Switching payroll provider: Mirela says the cutover must be at a quarter start and needs the bank mandate signed.",
        [
            Step(
                8,
                "we want to change payroll provider, see if mirela said when that can happen",
                (
                    _m(
                        "Payroll provider switch",
                        "We can only switch at the start of a quarter, so the earliest is the 1st. I need the new bank mandate signed two weeks before that. Mirela",
                    ),
                ),
            ),
            Step(5, "draft: we'll aim for the 1st, ask her to send the mandate form", ()),
            Step(
                3,
                "did mirela send the form",
                (
                    _m(
                        "Re: Payroll provider switch",
                        "Form attached. Both directors have to sign it, a scan is fine. Mirela",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "Your accountant sent a form for moving salaries to a new provider. You want to know who has to sign it.",
            ),
            Ask(
                0,
                "You asked your accountant when the move to a new salary provider could happen. You want to know what constraint she gave on timing.",
            ),
        ],
        pair="mirela",
    )
    kwame = _p("Kwame", "Boateng", "northgatefreight")
    c.add(
        "Kwame update",
        kwame,
        "twin",
        "Shipment held at customs: Kwame needs a commercial invoice with the HS code, and storage fees start after five days.",
        [
            Step(
                9,
                "kwame says something is stuck, can you look",
                (
                    _m(
                        "Shipment NG-5541 held at customs",
                        "Your shipment NG-5541 is held at customs. They want a commercial invoice showing the HS code for each item. Storage is free for five days, then $40 a day. Kwame",
                    ),
                ),
            ),
            Step(8, "draft a reply to kwame saying we'll send the invoice tomorrow", ()),
            Step(
                4,
                "any update from kwame on the shipment",
                (
                    _m(
                        "Re: Shipment NG-5541 held at customs",
                        "Invoice received and accepted. Released this morning, delivery Thursday before noon. One day of storage was charged: $40. Kwame",
                    ),
                ),
            ),
            _routine(
                2, kwame, "Rates from January", "Our rates go up 3 percent from January. New sheet attached. Kwame"
            ),
        ],
        [
            Ask(
                2,
                "A delivery of yours was held up by the authorities and you sent the paperwork they asked for. You want to know whether it got released and whether you were charged anything for the wait.",
            ),
        ],
        pair="kwame",
    )
    c.add(
        "Reply to Kwame",
        kwame,
        "twin",
        "Damage claim: two pallets arrived crushed, Kwame needs photos within seven days and offered a $900 settlement.",
        [
            Step(
                11,
                "two pallets came in crushed last week. see if kwame said how to claim",
                (
                    _m(
                        "Damage claim for delivery NG-5498",
                        "Sorry about the pallets. To open a claim I need photos of the damage and the signed delivery note within seven days of delivery. Kwame",
                    ),
                ),
            ),
            Step(9, "draft a reply with the photos attached, ask how long a claim takes", ()),
            Step(
                4,
                "did kwame come back on the claim",
                (
                    _m(
                        "Re: Damage claim for delivery NG-5498",
                        "The insurer offers $900 as a full settlement, paid within 14 days if you accept. A formal assessment could get more but takes two months. Kwame",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "Goods arrived broken and the carrier came back with an offer to settle. You want to know how much was offered and what the alternative was.",
            ),
            Ask(
                0,
                "Goods arrived broken and you asked the carrier how to make a claim. You want to know what he needed from you and by when.",
            ),
        ],
        pair="kwame",
    )
    hana = _p("Hana", "Kobayashi", "kobayashidesign")
    c.add(
        "Hana thread",
        hana,
        "twin",
        "Logo revisions: Hana sent round two, you asked for the teal version without the gradient, and she delivered final files.",
        [
            Step(
                13,
                "hana sent new logo versions, what's in there",
                (
                    _m(
                        "Logo round two",
                        "Round two attached: option A in teal with a gradient, option B in navy, option C is the monogram only. One more round is included in the fee. Hana",
                    ),
                ),
            ),
            Step(11, "tell hana we like A but without the gradient. draft it", ()),
            Step(
                7,
                "has hana sent the final logo",
                (
                    _m(
                        "Re: Logo round two",
                        "Flat teal version attached as SVG and PNG, plus a one-colour version for stamps. That uses up the included rounds. Hana",
                    ),
                ),
            ),
            _routine(
                3, hana, "Studio newsletter", "We moved! New studio address is in the footer. Come by for coffee. Hana"
            ),
        ],
        [
            Ask(
                2,
                "You asked your designer for one change to the option you liked. You want to know whether she delivered it and in what formats.",
            ),
        ],
        pair="hana",
    )
    c.add(
        "Email to Hana",
        hana,
        "twin",
        "Design retainer: Hana is raising her hourly rate from $95 to $110 in the new contract and offered to keep the old rate for a 12-month commitment.",
        [
            Step(
                8,
                "hana sent a new contract i think. what changed",
                (
                    _m(
                        "Retainer agreement for next year",
                        "New agreement attached. The only change is my hourly rate, which goes from $95 to $110 from the 1st. Hana",
                    ),
                ),
            ),
            Step(6, "ask if she'd keep the old rate if we commit to more hours. draft it", ()),
            Step(
                3,
                "what did hana say about the rate",
                (
                    _m(
                        "Re: Retainer agreement for next year",
                        "I can keep $95 if you commit to 12 months at 20 hours a month. Otherwise it is $110. Hana",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "Your designer was putting her price up and you asked whether she would keep the old one. You want to know what condition she set.",
            ),
            Ask(0, "Your designer sent new paperwork for next year. You want to know what she changed in it."),
        ],
        pair="hana",
    )
    lucas = _p("Lucas", "Ferreira", "ferreiraproperties")
    c.add(
        "Lucas follow-up",
        lucas,
        "twin",
        "Office lease renewal: Lucas proposed a 6 percent rent increase for a two-year term and agreed to 4 percent for three years.",
        [
            Step(
                12,
                "lucas sent the renewal terms, can you pull them up",
                (
                    _m(
                        "Lease renewal, suite 4B",
                        "Renewal offer for suite 4B: two-year term, rent up 6 percent, everything else unchanged. Please answer by the end of the month. Lucas",
                    ),
                ),
            ),
            Step(10, "draft a counter: we'd sign three years if he caps it at 3 percent", ()),
            Step(
                6,
                "did lucas respond to the counter",
                (
                    _m(
                        "Re: Lease renewal, suite 4B",
                        "The owner will not go to 3, but agrees to 4 percent if you sign for three years. Draft lease to follow. Lucas",
                    ),
                ),
            ),
            _routine(2, lucas, "Fire drill on the 9th", "Building-wide fire drill on the 9th at 10. Lucas"),
        ],
        [
            Ask(
                2,
                "You made a counter-offer to your landlord's agent on the office terms. You want to know where the owner landed.",
            ),
        ],
        pair="lucas",
    )
    c.add(
        "Check in with Lucas",
        lucas,
        "twin",
        "Parking: the building is re-allocating spaces, you get three instead of five, and a fourth costs $120 a month.",
        [
            Step(
                7,
                "something about parking from lucas? check",
                (
                    _m(
                        "Parking re-allocation",
                        "From next month every tenant gets spaces by floor area. That gives you three instead of five. Extra spaces are $120 a month each, subject to availability. Lucas",
                    ),
                ),
            ),
            Step(5, "draft a reply asking for one extra space", ()),
            Step(
                2,
                "did lucas confirm the extra space",
                (
                    _m(
                        "Re: Parking re-allocation",
                        "One extra space confirmed: number 27, on level two. Billing starts on the 1st. Lucas",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "You asked the building agent for an additional spot for a car. You want to know whether you got it and which one.",
            ),
            Ask(
                0,
                "The building changed how car spots are shared out. You want to know how many you ended up with by default.",
            ),
        ],
        pair="lucas",
    )
    sunniva = _p("Sunniva", "Dahl", "dahlrecruit")
    c.add(
        "Sunniva emails",
        sunniva,
        "twin",
        "Reference check for the operations hire: one reference from the former manager is still missing and the candidate has another offer.",
        [
            Step(
                10,
                "sunniva was checking references for the ops hire, where is that",
                (
                    _m(
                        "References for the operations candidate",
                        "Two of three references are in and both are strong. The former manager has not answered my calls. I will try again Monday. Sunniva",
                    ),
                ),
            ),
            Step(7, "draft a note asking if we can proceed with two", ()),
            Step(
                4,
                "what did sunniva say",
                (
                    _m(
                        "Re: References for the operations candidate",
                        "You can, but note the candidate told me she has another offer and must answer them by Friday. Sunniva",
                    ),
                ),
            ),
            _routine(1, sunniva, "Salary survey", "Our annual salary survey is out. Copy attached. Sunniva"),
        ],
        [
            Ask(
                2,
                "Your recruiter told you there was time pressure on a candidate you were checking up on. You want to know what the deadline was and why.",
            ),
        ],
        pair="sunniva",
    )
    c.add(
        "Follow up with Sunniva",
        sunniva,
        "twin",
        "Interview panel for the finance role: one interviewer dropped out, Sunniva moved the panel to Thursday at 2 and needs a room.",
        [
            Step(
                6,
                "the finance interviews need rescheduling, see what sunniva proposed",
                (
                    _m(
                        "Finance role: panel needs to move",
                        "One of your interviewers cannot make Tuesday. I can move the whole panel to Thursday at 2, all three candidates back to back. I need a room for three hours. Sunniva",
                    ),
                ),
            ),
            Step(4, "draft: thursday works, we'll use the board room", ()),
            Step(
                2,
                "is the panel confirmed",
                (
                    _m(
                        "Re: Finance role: panel needs to move",
                        "Confirmed with all three candidates. The second one will join by video, so please have a screen in the room. Sunniva",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "A set of interviews was moved to a new day and your recruiter confirmed it. You want to know what special arrangement one of the candidates needs.",
            ),
            Ask(
                0, "A set of interviews had to be moved. You want to know why and what new slot the recruiter proposed."
            ),
        ],
        pair="sunniva",
    )
    emre = _p("Emre", "Yildiz", "yildizit")
    c.add(
        "Emre check",
        emre,
        "twin",
        "Laptop order: four of the six laptops are back-ordered for three weeks and Emre offered a different model that is in stock.",
        [
            Step(
                11,
                "where are the laptops we ordered from emre",
                (
                    _m(
                        "Your order of six laptops",
                        "Two of the six are here and ready. The other four are back-ordered, about three weeks. Emre",
                    ),
                ),
            ),
            Step(9, "draft a reply asking if there's anything he can do to speed it up", ()),
            Step(
                5,
                "did emre reply about the laptops",
                (
                    _m(
                        "Re: Your order of six laptops",
                        "I can swap the four for the 14-inch model that is in stock: same memory, slightly smaller screen, $60 less each. Ships tomorrow if you say yes. Emre",
                    ),
                ),
            ),
            _routine(2, emre, "Patch night", "Reminder: patch night is the first Tuesday. Leave machines on. Emre"),
        ],
        [
            Ask(
                2,
                "Part of a computer order was delayed and your IT supplier suggested a way around it. You want to know what he offered.",
            ),
        ],
        pair="emre",
    )
    c.add(
        "Email to Emre",
        emre,
        "twin",
        "VPN licences: the renewal covers 25 seats, you have 31 users, and Emre quoted the extra six.",
        [
            Step(
                7,
                "emre sent a renewal for the vpn, what does it say",
                (
                    _m(
                        "VPN licence renewal",
                        "Your VPN licence renews on the 30th: 25 seats, $1,125 for the year. You currently have 31 active users, so six people will be locked out unless you add seats. Emre",
                    ),
                ),
            ),
            Step(5, "draft: add the six seats, ask what that costs", ()),
            Step(
                3,
                "what's the price for the extra seats",
                (
                    _m(
                        "Re: VPN licence renewal",
                        "Six more seats are $270 for the year, so $1,395 in total. Invoice follows. Emre",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "You asked your IT supplier to add capacity to a remote-access subscription. You want to know what the total came to.",
            ),
            Ask(
                0,
                "Your IT supplier warned you about a mismatch in a remote-access subscription that was coming up for renewal. You want to know what the problem was.",
            ),
        ],
        pair="emre",
    )

    # --- lookalikes: the first request is nearly the same, the difference comes later ------------------
    greta = _p("Greta", "Lindqvist", "lindqvistcatering")
    c.add(
        "Email to Greta",
        greta,
        "lookalike",
        "Catering for the team lunch: the headcount went from 40 to 55 and Greta needs to know about a nut allergy.",
        [
            Step(
                12,
                "can you check what greta quoted us for catering",
                (
                    _m(
                        "Catering quote",
                        "Quote for the team lunch on the 8th: buffet for 40 at $22 a head, $880 in total, drinks included. Greta",
                    ),
                ),
            ),
            Step(9, "tell greta it's now 55 people. draft it", ()),
            Step(
                6,
                "did greta update the catering quote",
                (
                    _m(
                        "Re: Catering quote",
                        "55 is fine: $1,210 in total. One thing: someone on your list has a nut allergy, so I will swap the satay for grilled chicken unless you object. Greta",
                    ),
                ),
            ),
            _routine(2, greta, "Thank you", "Thanks for the kind review! Greta"),
        ],
        [
            Ask(
                2,
                "The number of people for a catered meal went up and the caterer adjusted the menu for a dietary reason. You want to know what she is changing.",
            ),
        ],
        pair="greta",
    )
    c.add(
        "Greta follow-up",
        greta,
        "lookalike",
        "Catering for the client dinner: Greta needs a deposit by Friday and the wine pairing is extra.",
        [
            Step(
                10,
                "check what greta quoted for the catering",
                (
                    _m(
                        "Catering quote (dinner)",
                        "Quote for the client dinner on the 19th: three courses for 16 at $68 a head, $1,088. Wine pairing is $24 a head on top. Greta",
                    ),
                ),
            ),
            Step(8, "draft a reply: yes to the dinner, no wine pairing", ()),
            Step(
                5,
                "has greta confirmed the catering",
                (
                    _m(
                        "Re: Catering quote (dinner)",
                        "Confirmed without the pairing. I need a 30 percent deposit by Friday to order the fish. Greta",
                    ),
                ),
            ),
            _routine(1, greta, "Menu cards", "Do you want printed menu cards? They are free. Greta"),
        ],
        [
            Ask(
                2,
                "You accepted a caterer's offer for a seated evening meal. You want to know what she needs from you up front and by when.",
            ),
        ],
        pair="greta",
    )
    bashir = _p("Bashir", "Rahimi", "rahimimotors")
    c.add(
        "Bashir update",
        bashir,
        "lookalike",
        "Service on the white van: the brake pads had to be replaced, which added $310.",
        [
            Step(
                11,
                "the van is at bashir's for a service, any word",
                (
                    _m(
                        "Van service",
                        "The white van is on the lift now. Standard service is $240, ready tomorrow afternoon. Bashir",
                    ),
                ),
            ),
            Step(10, "ask bashir to also check the brakes. draft it", ()),
            Step(
                8,
                "what did bashir find",
                (
                    _m(
                        "Re: Van service",
                        "Good thing you asked: the front brake pads were nearly gone. I replaced them, that adds $310. Ready for pickup now. Bashir",
                    ),
                ),
            ),
            _routine(3, bashir, "Winter tyres", "Winter tyre offer this month, 15 percent off a set. Bashir"),
        ],
        [
            Ask(
                2,
                "You asked the garage to look at one more thing on a vehicle that was in for maintenance. You want to know what he found and what it cost.",
            ),
        ],
        pair="bashir",
    )
    c.add(
        "Reply to Bashir",
        bashir,
        "lookalike",
        "Service on the blue van: pickup is delayed because an alternator is on order.",
        [
            Step(
                9,
                "bashir has the van for a service, check for news",
                (_m("Van service (blue one)", "The blue van is in. Standard service is $240. Bashir"),),
            ),
            Step(7, "ask when we can pick it up. draft", ()),
            Step(
                5,
                "when is the van ready",
                (
                    _m(
                        "Re: Van service (blue one)",
                        "Not this week, I am afraid. The alternator is failing and the new one arrives Tuesday. Pickup Wednesday morning. The part is $185 fitted. Bashir",
                    ),
                ),
            ),
            _routine(2, bashir, "Loyalty stamp", "You are one service away from a free oil change. Bashir"),
        ],
        [
            Ask(
                2,
                "A vehicle of yours could not be collected from the garage when you expected. You want to know what was holding it up and when it would be ready.",
            ),
        ],
        pair="bashir",
    )
    yolanda = _p("Yolanda", "Cruz", "cruztranslations")
    c.add(
        "Yolanda thread",
        yolanda,
        "lookalike",
        "Spanish translation of the onboarding guide: Yolanda delivered it and asked how to render the word onboarding.",
        [
            Step(
                10,
                "yolanda is doing a translation for us, see where it stands",
                (
                    _m(
                        "Translation job",
                        "I have started on the onboarding guide into Spanish, 18 pages. Delivery on the 6th, $540. Yolanda",
                    ),
                ),
            ),
            Step(7, "draft a note asking if she can deliver two days earlier", ()),
            Step(
                5,
                "did yolanda deliver",
                (
                    _m(
                        "Re: Translation job",
                        "Delivered early, file attached. One question: do you want the word onboarding kept in English or rendered as incorporación? I used the Spanish one. Yolanda",
                    ),
                ),
            ),
            _routine(
                2,
                yolanda,
                "Rate card",
                "My rate card for next year is attached. No change for existing clients. Yolanda",
            ),
        ],
        [
            Ask(
                2,
                "Your translator handed in a document and raised a question about how to handle one particular term. You want to know what the question was and what she went with.",
            ),
        ],
        pair="yolanda",
    )
    c.add(
        "Email to Yolanda",
        yolanda,
        "lookalike",
        "Portuguese translation of the distribution contract: it needs a certified copy, which takes three more days.",
        [
            Step(
                9,
                "check on the translation yolanda is doing for us",
                (
                    _m(
                        "Translation job (contract)",
                        "The distribution contract into Portuguese is under way, 11 pages. Delivery on the 10th, $495. Yolanda",
                    ),
                ),
            ),
            Step(6, "ask yolanda if the partner's bank will accept her translation as is. draft it", ()),
            Step(
                4,
                "what did yolanda say",
                (
                    _m(
                        "Re: Translation job (contract)",
                        "For a bank it has to be a certified translation with my stamp and a notary's signature. That takes three more working days and costs $120 extra. Yolanda",
                    ),
                ),
            ),
            _routine(1, yolanda, "Away in August", "I will be away for the first two weeks of August. Yolanda"),
        ],
        [
            Ask(
                2,
                "You asked your translator whether an official institution abroad would accept her work on a legal document. You want to know what extra step she said was needed.",
            ),
        ],
        pair="yolanda",
    )
    pavel = _p("Pavel", "Novak", "novakinsurance")
    c.add(
        "Pavel follow-up",
        pavel,
        "lookalike",
        "Office contents policy renewal: the premium rises 8 percent unless you send an alarm certificate.",
        [
            Step(
                13,
                "pavel sent a policy renewal, take a look",
                (
                    _m(
                        "Policy renewal",
                        "Your office contents policy renews on the 1st. Premium this year is $1,840. Pavel",
                    ),
                ),
            ),
            Step(10, "draft a reply asking why it went up", ()),
            Step(
                7,
                "did pavel explain",
                (
                    _m(
                        "Re: Policy renewal",
                        "The insurer added 8 percent because we have no alarm certificate on file. Send me a current one and I can get it back to last year's $1,704. Pavel",
                    ),
                ),
            ),
            _routine(3, pavel, "Claims hotline", "New claims hotline number from January, see attached card. Pavel"),
        ],
        [
            Ask(
                2,
                "The price of a cover for your office went up and your broker explained how to get it back down. You want to know what document he needs.",
            ),
        ],
        pair="pavel",
    )
    c.add(
        "Email Pavel Novak",
        pavel,
        "lookalike",
        "Liability policy renewal: Pavel needs the current headcount and the client asked for a higher coverage limit.",
        [
            Step(
                11,
                "there's a policy renewal from pavel, have a look",
                (
                    _m(
                        "Policy renewal (liability)",
                        "Your liability policy renews on the 15th. To quote I need your current headcount and turnover. Pavel",
                    ),
                ),
            ),
            Step(8, "draft: headcount is 34, and ask what raising the limit to 2 million would cost", ()),
            Step(
                5,
                "what did pavel quote",
                (
                    _m(
                        "Re: Policy renewal (liability)",
                        "With 34 staff the base premium is $2,260. Raising the limit from 1 to 2 million adds $390 a year. Pavel",
                    ),
                ),
            ),
            _routine(2, pavel, "Certificate of insurance", "Your certificate for the landlord is attached. Pavel"),
        ],
        [
            Ask(
                2,
                "You asked your broker what it would cost to double the maximum payout on a cover. You want to know the number.",
            ),
        ],
        pair="pavel",
    )
    aroha = _p("Aroha", "Ngata", "ngatapress")
    c.add(
        "Aroha emails",
        aroha,
        "lookalike",
        "Opinion piece for the trade magazine: Aroha wants 200 words cut and a different headline.",
        [
            Step(
                9,
                "aroha has feedback on the article, can you see what",
                (
                    _m(
                        "Your article",
                        "Thanks for the opinion piece. I like the argument. Notes to follow once the section editor has read it. Aroha",
                    ),
                ),
            ),
            Step(7, "ask aroha when we'll get the notes. draft", ()),
            Step(
                5,
                "any notes from aroha yet",
                (
                    _m(
                        "Re: Your article",
                        "Here they are: it runs 200 words over, so please cut the second anecdote, and the headline needs to say what you are arguing for. Deadline Friday noon. Aroha",
                    ),
                ),
            ),
            _routine(2, aroha, "Subscription offer", "Contributors get half off a subscription this month. Aroha"),
        ],
        [
            Ask(
                2,
                "An editor sent notes on a piece you wrote arguing a point of view. You want to know what she asked you to change.",
            ),
        ],
        pair="aroha",
    )
    c.add(
        "Reply to Aroha",
        aroha,
        "lookalike",
        "Interview feature: the publication date moved to the 14th and Aroha needs a photo credit.",
        [
            Step(
                8,
                "see what aroha said about the article",
                (
                    _m(
                        "Your article (the interview)",
                        "The interview with you is edited and reads well. I will send a proof before it runs. Aroha",
                    ),
                ),
            ),
            Step(6, "ask aroha when it's coming out. draft it", ()),
            Step(
                4,
                "did aroha say when it runs",
                (
                    _m(
                        "Re: Your article (the interview)",
                        "It has moved from the 7th to the 14th because of the awards special. I also need the name of whoever took your portrait for the credit line. Aroha",
                    ),
                ),
            ),
            _routine(1, aroha, "Reader event", "We are hosting a reader evening on the 28th, you are welcome. Aroha"),
        ],
        [
            Ask(
                2,
                "A feature about you in a magazine got a new run date. You want to know when it runs now and what the editor still needs from you.",
            ),
        ],
        pair="aroha",
    )
    stellan = _p("Stellan", "Berg", "bergcarpentry")
    c.add(
        "Stellan update",
        stellan,
        "lookalike",
        "Standing desks order: one desk arrived with a scratched top and Stellan is sending a replacement.",
        [
            Step(
                12,
                "stellan was delivering furniture, check how that went",
                (
                    _m(
                        "Furniture order",
                        "The eight standing desks go out on Tuesday. Someone needs to be there between 8 and 12. Stellan",
                    ),
                ),
            ),
            Step(9, "one of them came scratched. draft a note to stellan with that", ()),
            Step(
                6,
                "what's stellan doing about it",
                (
                    _m(
                        "Re: Furniture order",
                        "Sorry about that. A new top is being made and I will fit it myself on the 3rd. Keep using the desk until then. Stellan",
                    ),
                ),
            ),
            _routine(2, stellan, "Workshop open day", "Open day at the workshop on Saturday, bring the kids. Stellan"),
        ],
        [
            Ask(
                2,
                "One piece in a delivery of office furniture arrived damaged and you told the maker. You want to know how and when he is putting it right.",
            ),
        ],
        pair="stellan",
    )
    c.add(
        "Message for Stellan",
        stellan,
        "lookalike",
        "Bookshelves order: oak is unavailable and Stellan offered walnut at $90 more per unit.",
        [
            Step(
                10,
                "check on the furniture stellan is making",
                (
                    _m(
                        "Furniture order (shelving)",
                        "I am starting the six bookshelves next week. Finish as agreed. Stellan",
                    ),
                ),
            ),
            Step(8, "ask stellan for a delivery date. draft", ()),
            Step(
                5,
                "did stellan give a date",
                (
                    _m(
                        "Re: Furniture order (shelving)",
                        "Problem: my supplier has no oak boards for a month. I can build them in walnut for $90 more each and deliver on the 22nd, or wait for the oak. Stellan",
                    ),
                ),
            ),
            _routine(1, stellan, "Offcuts", "I have offcuts if anyone wants firewood. Stellan"),
        ],
        [
            Ask(
                2,
                "The wood you wanted for some storage units could not be had. You want to know what the maker proposed and the price difference.",
            ),
        ],
        pair="stellan",
    )

    # --- replaced: an older agent, then the newer one that took the errand over ---------------------------
    ilse = _p("Ilse", "Vermeulen", "vermeulenvenues")
    c.add(
        "Email to Ilse",
        ilse,
        "replaced",
        "Conference room for the client workshop, first booking: Ilse quoted the room for the 9th and put a hold on it.",
        [
            Step(
                34,
                "ask ilse if the big conference room is free for our client workshop. see if she already wrote",
                (
                    _m(
                        "Conference room availability",
                        "The big room is free on the 9th. Full day is $1,900 with the standard setup. Shall I put a hold on it? Ilse",
                    ),
                ),
            ),
            Step(31, "yes, draft a reply asking her to hold it", ()),
            Step(
                27,
                "did ilse confirm the hold",
                (_m("Re: Conference room availability", "Hold placed for the 9th, valid for three weeks. Ilse"),),
            ),
        ],
        [],
        stale=True,
        pair="ilse",
    )
    c.add(
        "Ilse follow-up",
        ilse,
        "replaced",
        "Conference room for the client workshop, after the date changed: Ilse moved it to the 16th at a new price with catering and needs a signed form.",
        [
            Step(
                8,
                "the workshop moved a week. see what ilse can do about the room",
                (
                    _m(
                        "Your workshop: new date",
                        "I can move you to the 16th. That day the room only comes with catering, so it is $2,150 all in. The old hold is cancelled. Ilse",
                    ),
                ),
            ),
            Step(6, "draft: fine, book the 16th", ()),
            Step(
                3,
                "is the room booked",
                (
                    _m(
                        "Re: Your workshop: new date",
                        "Almost: I need the booking form signed and returned by the 5th, otherwise the room is released. Form attached. Ilse",
                    ),
                ),
            ),
        ],
        [
            Ask(
                0,
                "A room booking for an event with clients had to move to a different day, and the venue gave a new price. You want to know the new figure and why it changed.",
            ),
            Ask(
                2,
                "After a room booking was moved to a new day, the venue asked for one last thing before it is final. You want to know what and by when.",
            ),
        ],
        pair="ilse",
    )
    rafael = _p("Rafael", "Quintero", "quinteroweb")
    c.add(
        "Rafael thread",
        rafael,
        "replaced",
        "Website redesign, first proposal: Rafael proposed the full rebuild including the blog migration over eight weeks.",
        [
            Step(
                38,
                "rafael sent a proposal for the website, summarise it",
                (
                    _m(
                        "Website redesign proposal",
                        "Proposal attached: full rebuild, new design system, blog migration included. Eight weeks, $18,000, half up front. Rafael",
                    ),
                ),
            ),
            Step(35, "draft a reply saying it's over budget and ask what can be cut", ()),
            Step(
                30,
                "anything from rafael",
                (
                    _m(
                        "Re: Website redesign proposal",
                        "Understood. Let me rework the scope and come back to you with a leaner version. Rafael",
                    ),
                ),
            ),
        ],
        [],
        stale=True,
        pair="rafael",
    )
    c.add(
        "Rafael follow-up",
        rafael,
        "replaced",
        "Website redesign, revised proposal: Rafael dropped the blog migration, cut the price and can start on the 5th.",
        [
            Step(
                9,
                "rafael came back with a new version of the website proposal, what's different",
                (
                    _m(
                        "Revised website proposal",
                        "Leaner version: I dropped the blog migration and the custom illustrations. Five weeks, $14,500. I can start on the 5th if you confirm this week. Rafael",
                    ),
                ),
            ),
            Step(7, "draft: we accept, ask about payment terms", ()),
            Step(
                4,
                "did rafael answer on payment",
                (
                    _m(
                        "Re: Revised website proposal",
                        "Three instalments: 40 percent at kickoff, 30 at design sign-off, 30 at launch. Contract attached. Rafael",
                    ),
                ),
            ),
        ],
        [
            Ask(
                0,
                "A web developer came back with a slimmed-down version of an offer you had found too expensive. You want to know what he took out to get the price down.",
            ),
            Ask(
                2,
                "You accepted a web developer's reworked offer and asked how you would pay. You want to know how the payments are split.",
            ),
        ],
        pair="rafael",
    )
    meiling = _p("Mei-Ling", "Tan", "tanbenefits")
    c.add(
        "Check with Mei-Ling",
        meiling,
        "replaced",
        "Staff health plan, last cycle: Mei-Ling sent the plan options and you kept the standard plan.",
        [
            Step(
                36,
                "mei-ling sent the health plan options, what are they",
                (
                    _m(
                        "Health plan options",
                        "Three options for the staff plan this cycle: basic at $310 per head, standard at $365, premium at $440. You are on standard today. Mei-Ling",
                    ),
                ),
            ),
            Step(33, "draft a reply: we stay on standard", ()),
            Step(
                29,
                "did mei-ling confirm",
                (_m("Re: Health plan options", "Confirmed, standard plan renewed for everyone. Mei-Ling"),),
            ),
        ],
        [],
        stale=True,
        pair="meiling",
    )
    c.add(
        "Mei-Ling update",
        meiling,
        "replaced",
        "Staff health plan, this enrolment: the deadline was extended to the 22nd and a dental add-on is available.",
        [
            Step(
                7,
                "enrolment is open again, see what mei-ling sent this time",
                (
                    _m(
                        "Open enrolment",
                        "Open enrolment has started. New this time: an optional dental add-on at $28 per head per month. Forms are due on the 15th. Mei-Ling",
                    ),
                ),
            ),
            Step(5, "ask mei-ling if we can have more time, half the team is travelling. draft", ()),
            Step(
                2,
                "did we get more time",
                (_m("Re: Open enrolment", "Yes, I got you an extension to the 22nd, but that is final. Mei-Ling"),),
            ),
        ],
        [
            Ask(
                2,
                "You asked your benefits adviser for more time to return staff sign-up forms. You want to know whether you got it and the new cut-off.",
            ),
            Ask(
                0,
                "Staff sign-up for health cover opened again and there was something new on offer this time. You want to know what it was and what it costs.",
            ),
        ],
        pair="meiling",
    )
    dmitri = _p("Dmitri", "Volkov", "volkovauditors")
    c.add(
        "Email to Dmitri",
        dmitri,
        "replaced",
        "Annual audit, opening request: Dmitri asked for the first batch of documents and you sent the bank statements.",
        [
            Step(
                41,
                "the audit is starting, see what dmitri wants first",
                (
                    _m(
                        "Audit: initial document request",
                        "To start we need: bank statements for all accounts, the trial balance and the signed board minutes. Dmitri",
                    ),
                ),
            ),
            Step(38, "draft a reply: statements attached, the rest next week", ()),
            Step(
                33,
                "did dmitri acknowledge",
                (_m("Re: Audit: initial document request", "Statements received, thank you. Dmitri"),),
            ),
        ],
        [],
        stale=True,
        pair="dmitri",
    )
    c.add(
        "Dmitri follow-up",
        dmitri,
        "replaced",
        "Annual audit, second round: Dmitri wants the fixed asset register by the 12th and queried the depreciation on the vehicles.",
        [
            Step(
                8,
                "dmitri has more audit questions, what now",
                (
                    _m(
                        "Audit: follow-up requests",
                        "Second round: please send the fixed asset register by the 12th. Also, the depreciation on the two vehicles looks too low: which rate did you use? Dmitri",
                    ),
                ),
            ),
            Step(6, "draft: register is coming friday, we used 20 percent straight line", ()),
            Step(
                3,
                "is dmitri happy with that",
                (
                    _m(
                        "Re: Audit: follow-up requests",
                        "20 percent is acceptable, but one vehicle was bought mid-year and needs a half-year charge. Please correct and resend the schedule. Dmitri",
                    ),
                ),
            ),
        ],
        [
            Ask(
                2,
                "You told the auditor which rate you used to write down some assets. You want to know whether he accepted it and what he asked you to correct.",
            ),
            Ask(
                0,
                "The auditor came back with a second round of requests. You want to know what he asked for and the due date.",
            ),
        ],
        pair="dmitri",
    )
    assert len(c.specs) == CORE, len(c.specs)
    return c.specs


# --- fillers ---------------------------------------------------------------------------------------------
# Each topic: (what the user first says, subject, first mail, follow-up the user asks, reply mail, gist). ``{x}`` and
# ``{y}`` take the topic's own values, so two fillers on one topic still differ in the facts.

_FILLER_TOPICS: list[dict[str, Any]] = [
    {
        "say": "{f} wrote about the window cleaning, check what",
        "subject": "Window cleaning schedule",
        "mail": "We can do the outside windows every {x} weeks, {y} per visit. First visit next Tuesday at 7. {F}",
        "ask": "ask {f} if they can come after 6pm instead. draft it",
        "reply": "Evenings are possible for a {y} surcharge per visit. {F}",
        "gist": "Window cleaning contract: visits every {x} weeks, with a question about evening visits.",
        "values": [("four", "$85"), ("six", "$95"), ("eight", "$110"), ("two", "$70")],
    },
    {
        "say": "see what {f} said about the coffee machine",
        "subject": "Coffee machine lease",
        "mail": "The {x} machine is {y} a month on a 24-month lease, beans not included. {F}",
        "ask": "ask {f} whether maintenance is included. draft",
        "reply": "Descaling twice a year is included; call-outs are extra. {F}",
        "gist": "Leasing a coffee machine ({x} model) and what maintenance covers.",
        "values": [("two-group", "$139"), ("bean-to-cup", "$89"), ("filter", "$45"), ("capsule", "$32")],
    },
    {
        "say": "{f} has the dates for the first aid course, find them",
        "subject": "First aid training dates",
        "mail": "I can run the course on the {x} or the {y}, six people minimum, half a day. {F}",
        "ask": "draft a reply to {f} taking the first date",
        "reply": "Booked. Please send names for the certificates. {F}",
        "gist": "Booking a first aid course for staff on one of two dates ({x} or {y}).",
        "values": [("3rd", "17th"), ("11th", "25th"), ("6th", "20th"), ("9th", "23rd")],
    },
    {
        "say": "did {f} send the numbers for the stand at the trade fair",
        "subject": "Trade fair stand",
        "mail": "A {x} square metre stand in hall {y} is available, corner position. Power and carpet included. {F}",
        "ask": "ask {f} about the cost of a bigger one. draft it",
        "reply": "The next size up is double the area and about 80 percent more. {F}",
        "gist": "A stand at a trade fair: {x} square metres in hall {y}.",
        "values": [("9", "3"), ("12", "5"), ("15", "2"), ("18", "7")],
    },
    {
        "say": "check the email from {f} about the domain names",
        "subject": "Domain renewals",
        "mail": "{x} of your domains expire next month. Renewing all of them for {y} years saves 10 percent. {F}",
        "ask": "draft: renew all, ask {f} to drop the .biz one",
        "reply": "Done, .biz will lapse. {F}",
        "gist": "Renewing {x} internet domains for {y} years.",
        "values": [("Four", "two"), ("Seven", "three"), ("Three", "five"), ("Nine", "one")],
    },
    {
        "say": "{f} was going to send feedback on the pitch deck",
        "subject": "Deck feedback",
        "mail": "Slides {x} to {y} are the weakest: too much text. The closing slide is great. {F}",
        "ask": "thank {f} and ask for an example of a good slide. draft",
        "reply": "Attached is one from a deck I liked. {F}",
        "gist": "Feedback on a pitch deck: slides {x} to {y} had too much text.",
        "values": [("4", "7"), ("9", "12"), ("2", "5"), ("14", "16")],
    },
    {
        "say": "what did {f} say about the plants for the office",
        "subject": "Office plants",
        "mail": "I suggest {x} large plants and {y} desk plants, watered weekly by us. {F}",
        "ask": "ask {f} which ones survive low light. draft it",
        "reply": "Snake plants and pothos will be fine anywhere. {F}",
        "gist": "Office plants with a weekly watering service: {x} large and {y} small.",
        "values": [("six", "20"), ("four", "12"), ("eight", "30"), ("three", "10")],
    },
    {
        "say": "see if {f} confirmed the speaker slot",
        "subject": "Speaker slot at the meetup",
        "mail": "You have the {x} slot, {y} minutes including questions. Slides by the day before please. {F}",
        "ask": "draft a reply asking {f} if there is a microphone",
        "reply": "Handheld and a headset, your choice. {F}",
        "gist": "A talk at a meetup: the {x} slot, {y} minutes.",
        "values": [("second", "25"), ("opening", "15"), ("closing", "30"), ("third", "20")],
    },
    {
        "say": "{f} emailed about the water cooler, what's up",
        "subject": "Water cooler service",
        "mail": "The filter is due for a change. Technician can come {x}; it takes {y} minutes. {F}",
        "ask": "draft: that day works, morning please",
        "reply": "Morning it is. {F}",
        "gist": "Water cooler filter change by a technician on {x}.",
        "values": [("Monday", "20"), ("Wednesday", "30"), ("Friday", "15"), ("Thursday", "45")],
    },
    {
        "say": "look for {f}'s note on the team t-shirts",
        "subject": "T-shirt order",
        "mail": "Minimum order is {x} shirts. Two-colour print is {y} each at that quantity. {F}",
        "ask": "ask {f} for the price at double the quantity. draft",
        "reply": "About 15 percent less per shirt. {F}",
        "gist": "Ordering printed team t-shirts: minimum {x}, {y} each.",
        "values": [("24", "$11"), ("50", "$9"), ("36", "$10"), ("100", "$7")],
    },
    {
        "say": "{f} sent the agenda for the board meeting, pull it up",
        "subject": "Board meeting agenda",
        "mail": "Draft agenda: {x} items, the budget is item {y}. Papers go out a week before. {F}",
        "ask": "draft a note to {f}: move the budget to the top",
        "reply": "Moved. {F}",
        "gist": "Agenda for a board meeting with {x} items.",
        "values": [("six", "4"), ("eight", "5"), ("five", "3"), ("nine", "7")],
    },
    {
        "say": "what was {f}'s answer on the bike racks",
        "subject": "Bike racks",
        "mail": "The landlord allows racks for {x} bikes by the side entrance. Installation takes {y}. {F}",
        "ask": "ask {f} who pays for it. draft",
        "reply": "Split evenly between the tenants. {F}",
        "gist": "Installing bike racks for {x} bikes at the side entrance.",
        "values": [("ten", "a day"), ("six", "half a day"), ("sixteen", "two days"), ("eight", "a morning")],
    },
    {
        "say": "check whether {f} sent the survey results",
        "subject": "Customer survey results",
        "mail": "{x} responses so far. Satisfaction is {y} out of 10, delivery times are the main complaint. {F}",
        "ask": "draft: thanks, ask {f} for the raw comments",
        "reply": "Spreadsheet attached. {F}",
        "gist": "Customer survey: {x} responses, satisfaction {y} out of 10.",
        "values": [("212", "7.8"), ("96", "8.4"), ("340", "6.9"), ("58", "9.1")],
    },
    {
        "say": "{f} wrote about the cleaning rota i think",
        "subject": "Cleaning rota",
        "mail": "From next month we clean {x} evenings a week instead of {y}. Price unchanged. {F}",
        "ask": "ask {f} which evenings. draft it",
        "reply": "Monday, Wednesday and Friday unless you prefer otherwise. {F}",
        "gist": "Office cleaning changes to {x} evenings a week.",
        "values": [("three", "five"), ("two", "three"), ("four", "five"), ("five", "three")],
    },
    {
        "say": "find {f}'s email about the podcast recording",
        "subject": "Podcast recording",
        "mail": "Recording is on the {x}, remote, about {y} minutes. I will send questions ahead. {F}",
        "ask": "draft a reply asking {f} for the questions by friday",
        "reply": "Will do. {F}",
        "gist": "Being a guest on a podcast recorded on the {x}.",
        "values": [("18th", "40"), ("27th", "60"), ("2nd", "30"), ("13th", "50")],
    },
    {
        "say": "did {f} say anything about the charity run",
        "subject": "Charity run team",
        "mail": "We have {x} places for the {y} kilometre run. Entry fee is covered by the company. {F}",
        "ask": "draft: put me down, ask {f} about shirts",
        "reply": "Shirts are handed out at the start. {F}",
        "gist": "Company team for a {y} kilometre charity run, {x} places.",
        "values": [("12", "10"), ("8", "5"), ("20", "10"), ("6", "21")],
    },
]

_FILLER_PEOPLE = [
    ("Anouk", "Visser"), ("Benedikt", "Hauser"), ("Chiara", "Lombardi"), ("Darius", "Azizi"), ("Esme", "Whitlock"),
    ("Farid", "Haddad"), ("Gwen", "Pritchard"), ("Hamza", "Qureshi"), ("Isolde", "Brandt"), ("Jarrah", "Mills"),
    ("Katya", "Sokolova"), ("Leandro", "Paz"), ("Maren", "Holt"), ("Nikhil", "Bose"), ("Oona", "Kallio"),
    ("Piotr", "Zielinski"), ("Quentin", "Mercier"), ("Rosalind", "Ashby"), ("Santiago", "Vega"), ("Thandi", "Mokoena"),
    ("Ulrik", "Strand"), ("Valentina", "Russo"), ("Wim", "Janssens"), ("Xiomara", "Delgado"), ("Yusuf", "Demir"),
    ("Zofia", "Kaminska"), ("Abel", "Tesfaye"), ("Birgit", "Olsen"), ("Cormac", "Daly"), ("Delphine", "Roux"),
    ("Eamon", "Burke"), ("Freya", "Nystrom"), ("Goran", "Petrovic"), ("Henrietta", "Lowe"), ("Idris", "Bello"),
    ("Jolene", "Tran"), ("Kasper", "Lund"), ("Lourdes", "Ramos"), ("Mateus", "Costa"), ("Noor", "Siddiqui"),
    ("Osvaldo", "Pinto"), ("Petra", "Vogel"), ("Rohan", "Iyer"), ("Saskia", "de Boer"), ("Teodor", "Ionescu"),
    ("Una", "Gallagher"), ("Viktor", "Holm"), ("Wanjiru", "Kamau"), ("Yara", "Nasser"), ("Zeno", "Marini"),
    ("Agnes", "Falk"), ("Bruno", "Salvi"), ("Cecile", "Arnaud"), ("Desta", "Alemu"), ("Elif", "Aksoy"),
    ("Finn", "Magnusson"), ("Gaia", "Conti"), ("Hector", "Morales"), ("Imogen", "Shaw"), ("Jasper", "Thorne"),
    ("Kaito", "Mori"), ("Liesel", "Kraus"), ("Malik", "Okoye"), ("Nell", "Rowe"), ("Otto", "Fischer"),
    ("Pilar", "Navarro"), ("Rania", "Khalil"), ("Soren", "Bak"), ("Tilde", "Ek"), ("Uri", "Stein"),
]  # fmt: skip

# Vague name patterns; a pair never uses the same one twice.
_NAME_PATTERNS = [
    "Email to {F}",
    "{F} follow-up",
    "Reply to {F}",
    "{F} thread",
    "Check with {F}",
    "{F} update",
    "Message for {F}",
    "Follow up with {F}",
    "{F} emails",
    "Email {F} {L}",
    "{F} check",
    "Check in with {F}",
]
FILLERS_PER_CORE_PERSON = 2  # the directory grows around the people the questions are about, too


def filler_specs(count: int, taken: set[str], core_people: list[Person]) -> list[Spec]:
    """``count`` generated agents. Every third one belongs to a core person (so a larger directory also has more
    same-person agents to confuse with the asked-about ones); the rest go to other people, one or two each."""

    out: list[Spec] = []
    names = set(taken)
    others = [_p(first, last, f"{last.lower().replace(' ', '')}co") for first, last in _FILLER_PEOPLE]
    extra_for_core = [p for p in core_people for _ in range(FILLERS_PER_CORE_PERSON)]
    other_slots = [p for i, p in enumerate(others) for _ in range(1 if i % 3 == 2 else 2)]
    for i in range(count):
        person = extra_for_core.pop(0) if i % 3 == 2 and extra_for_core else other_slots.pop(0)
        topic = _FILLER_TOPICS[i % len(_FILLER_TOPICS)]
        x, y = topic["values"][(i // len(_FILLER_TOPICS)) % len(topic["values"])]
        fill = {"f": person.first.lower(), "F": person.first, "x": x, "y": y}
        name = next(
            n
            for k in range(len(_NAME_PATTERNS))
            if (n := _NAME_PATTERNS[(i + k) % len(_NAME_PATTERNS)].format(F=person.first, L=person.last)) not in names
        )
        names.add(name)
        first_day = 3 + (i * 7) % 11  # 3 to 13 days ago: active, like the core
        stale = i % 10 == 9  # one in ten fillers is an old agent, as in a real directory
        if stale:
            first_day += 20
        steps = [
            Step(first_day + 3, topic["say"].format(**fill), (_m(topic["subject"], topic["mail"].format(**fill)),)),
            Step(first_day, topic["ask"].format(**fill), ()),
        ]
        if i % 4 == 0:  # a quarter of them saw the reply come in
            steps.append(
                Step(
                    first_day - 2,
                    f"did {person.first.lower()} reply",
                    (_m("Re: " + topic["subject"], topic["reply"].format(**fill)),),
                )
            )
        out.append(Spec(name, person, "filler", topic["gist"].format(**fill), tuple(steps), stale=stale))
    return out


def specs(n: int = SIZES[-1]) -> list[Spec]:
    """The first ``n`` agents of the world (the core, then fillers)."""

    core = core_specs()
    people = list(dict.fromkeys(s.person for s in core))
    world = core + filler_specs(SIZES[-1] - CORE, {s.name for s in core}, people)
    names = [s.name for s in world]
    assert len(set(names)) == len(names), "agent names must be unique"
    return world[:n]


# Requests no agent has handled. ``near`` ones involve a person who already has agents.
NEW_ASKS: list[dict[str, str]] = [
    {"kind": "near", "person": "Nadia", "want": "You want your assistant to ask your printer, Nadia, whether she can print 200 name badges for a conference."},
    {"kind": "near", "person": "Callum", "want": "You want your assistant to ask Callum at the events venue whether they rent out a photo booth."},
    {"kind": "near", "person": "Mirela", "want": "You want your assistant to ask your accountant, Mirela, whether a home-office allowance for staff is tax deductible."},
    {"kind": "near", "person": "Kwame", "want": "You want your assistant to ask Kwame at the freight company for a price to ship a single crate to Dublin."},
    {"kind": "near", "person": "Hana", "want": "You want your assistant to ask your designer, Hana, whether she can make an animated version of your email signature."},
    {"kind": "near", "person": "Lucas", "want": "You want your assistant to ask Lucas, the building agent, whether you may put a sign with your company name in the lobby."},
    {"kind": "near", "person": "Sunniva", "want": "You want your assistant to ask your recruiter, Sunniva, to start looking for a summer intern."},
    {"kind": "near", "person": "Emre", "want": "You want your assistant to ask Emre, your IT supplier, to recommend a password manager for the team."},
    {"kind": "near", "person": "Greta", "want": "You want your assistant to ask Greta, the caterer, whether she does birthday cakes."},
    {"kind": "near", "person": "Pavel", "want": "You want your assistant to ask Pavel, your insurance broker, about travel cover for a trip to Japan."},
    {"kind": "near", "person": "Stellan", "want": "You want your assistant to ask Stellan, the carpenter, whether he can build a reception counter."},
    {"kind": "near", "person": "Dmitri", "want": "You want your assistant to ask Dmitri, the auditor, to recommend a bookkeeping course for a junior colleague."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to email the dog walker, Bettina, to ask whether she has room for one more dog on Thursdays."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to write to the piano tuner, Mr Okonkwo, to book a tuning before the holidays."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to ask your old professor, Dr Haverford, for a recommendation letter for a fellowship."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to email the allotment committee about the waiting list for a vegetable plot."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to write to the ski school in Zermatt to ask about beginner lessons in February."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to email your cousin Leopold to ask for grandmother's plum cake recipe."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to ask the marina office whether a winter berth is free for a small sailboat."},
    {"kind": "unrelated", "person": "", "want": "You want your assistant to write to the choir director, Ms Abernathy, to say you will miss rehearsal next week."},
]  # fmt: skip
