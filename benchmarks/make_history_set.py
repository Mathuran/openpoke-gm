"""Write the history-routing fixture: helpers whose telling detail is buried in their history (PAID unless --dry-run).

Each helper has three exchanges. The first mentions one specific detail; the last is a routine check that
also reports unrelated mail, which is what ends up on the helper's card. A follow-up about the detail can
then only be placed by reading the history.

The follow-up messages are written by a model that sees the detail alone: no helper name, task or person.
Two control groups: ``on_card`` (names the task and person, so the card is enough) and ``new`` (a detail no
helper has).

    python -m benchmarks.make_history_set --dry-run        # $0: placeholder wording
    python -m benchmarks.make_history_set                  # paid: two model calls, under $0.01
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from benchmarks.make_blind_paraphrases import _openrouter_call
from benchmarks.run import CHEAP_MODEL
from benchmarks.scenarios import HISTORY_FIXTURE

# Five matters per kind of task, so the kind of task alone never settles which helper a detail belongs to.
MATTERS = {
    "Dinner": [
        "the vegetarian tasting menu is confirmed",
        "they hold the table only until 7:15",
        "corkage is 20 dollars a bottle",
        "the private room needs a 400 dollar minimum",
        "there is a step at the entrance, so use the side door",
    ],
    "Venue": [
        "the projector uses an older HDMI adapter",
        "catering must come from their approved list",
        "the deposit is refundable until the 3rd",
        "the hall closes at ten sharp",
        "parking is limited to twelve cars",
    ],
    "Lease": [
        "the radiator in the back bedroom is being replaced",
        "cats are allowed but dogs are not",
        "the first month is half price if signed this week",
        "the storage locker costs extra",
        "the notice period is sixty days",
    ],
    "Flight": [
        "the layover in the second city is only 40 minutes",
        "one checked bag is included",
        "the seat change costs 30 dollars",
        "the voucher expires in March",
        "the return leg was moved to the morning",
    ],
    "Hiring": [
        "the candidate can only start after the exams",
        "they asked about remote Fridays",
        "the reference from the old manager is still missing",
        "the salary ask is 10 percent over band",
        "the take-home exercise was too long for them",
    ],
    "Invoice": [
        "the purchase order number was left off",
        "they pay on net 45 terms",
        "the VAT line was calculated twice",
        "half is billed on delivery",
        "the bank details changed last month",
    ],
    "Repair": [
        "the part is back-ordered for two weeks",
        "the technician needs access to the roof",
        "the warranty covers labour but not parts",
        "the leak is coming from the upstairs unit",
        "the quote goes up if it is done on a weekend",
    ],
    "Gift": [
        "the engraving takes five working days",
        "it only comes in the larger size now",
        "delivery needs a signature",
        "the shop can wrap it for free",
        "the colour she wanted is sold out",
    ],
}
NEW_MATTERS = [
    "the dog sitter wants the vet's number",
    "the passport photos were rejected for glare",
    "the piano tuner can come on Saturday",
    "the library fine was waived",
    "the marathon bib pickup is downtown",
    "the wine club shipment is paused",
    "the dentist moved to a new building",
    "the allotment waiting list is two years",
    "the ski rental includes a helmet",
    "the wedding registry closed early",
]
PEOPLE = [
    "Kira",
    "Noor",
    "Elif",
    "Tara",
    "Iris",
    "Mina",
    "Omar",
    "Lars",
    "Priya",
    "Theo",
    "Ana",
    "Bo",
    "Cleo",
    "Dara",
    "Enzo",
    "Femi",
    "Gita",
    "Hugo",
    "Ines",
    "Jun",
    "Kofi",
    "Lena",
    "Marek",
    "Nia",
    "Oskar",
    "Pia",
    "Quinn",
    "Rui",
    "Sana",
    "Timo",
    "Uma",
    "Vik",
    "Wren",
    "Xavi",
    "Yara",
    "Zane",
    "Alma",
    "Bram",
    "Cora",
    "Dov",
]
NOISE = [
    "a newsletter about a flight sale",
    "a restaurant's marketing mail",
    "an invoice reminder from a software vendor",
    "a calendar digest about a venue tour",
    "a shipping notice for a gift order",
    "a recruiter's cold email",
    "a landlord association bulletin",
    "a repair service coupon",
]

SYSTEM = "You write the short chat messages a busy person sends to their personal assistant."
PROMPT = (
    "Each numbered line is something you learned a while ago through your assistant. For each, write the one "
    "short message you would send now to bring it up again (ask about it, or ask to act on it). Word it the "
    "way you naturally would. Do not add names, places or the kind of errand. Reply with the same numbers, "
    "one message per line, nothing else.\n\n"
)


def cards() -> list[dict]:
    out = []
    people = iter(PEOPLE)
    for kind, matters in MATTERS.items():
        for matter in matters:
            person, i = next(people), len(out)
            email = f"{person.lower()}@{kind.lower()}.test"
            out.append(
                {
                    "name": f"{kind} {person}",
                    "age_days": i % 12,
                    "matter": matter,
                    "history": [
                        {
                            "request": f"sort out the {kind.lower()} with {person}",
                            "tool_result": f"From {email}: just so you know, {matter}.",
                            "response": f"Heard back from {person}: {matter}. Replied to confirm we got it.",
                        },
                        {"request": f"send {person} a thank you", "response": f"Sent a short thank you to {email}."},
                        {
                            "request": f"check whether {person} has written again",
                            "response": f"Nothing new from {person}. The search also turned up {NOISE[(i * 3 + 1) % len(NOISE)]}.",
                        },
                    ],
                }
            )
    return out


async def word(details: list[str], dry_run: bool) -> list[str]:
    if dry_run:
        return [f"what about the part where {d}?" for d in details]
    numbered = "\n".join(f"{i}. {d}" for i, d in enumerate(details, 1))
    response = await _openrouter_call(CHEAP_MODEL, SYSTEM, PROMPT + numbered)
    text = response["choices"][0]["message"]["content"]
    lines = {int(n): m.strip().strip('"') for n, m in re.findall(r"^\s*(\d+)[.)]\s*(.+)$", text, re.MULTILINE)}
    if sorted(lines) != list(range(1, len(details) + 1)):
        sys.exit(f"expected {len(details)} numbered messages, got {len(lines)}")
    return [lines[i] for i in sorted(lines)]


async def build(dry_run: bool) -> dict:
    helpers = cards()
    buried = await word([c["matter"] for c in helpers], dry_run)
    new = await word(NEW_MATTERS, dry_run)
    queries = [{"text": t, "expected": c["name"], "qkind": "buried"} for t, c in zip(buried, helpers)]
    for card in helpers[::3]:
        kind, person = card["name"].split(" ")
        queries.append(
            {"text": f"any news on the {kind.lower()} with {person}?", "expected": card["name"], "qkind": "on_card"}
        )
    queries += [{"text": t, "expected": None, "qkind": "new"} for t in new]
    return {"model": "dry-run" if dry_run else CHEAP_MODEL, "cards": helpers, "queries": queries}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="placeholder wording, printed; writes only with --out")
    parser.add_argument("--out", help=f"where to write (default for a paid run: {HISTORY_FIXTURE})")
    args = parser.parse_args(argv)
    data = asyncio.run(build(args.dry_run))
    if args.dry_run and not args.out:  # never replace the tracked fixture with placeholders
        print(json.dumps(data, indent=1))
        print(
            f"dry run, nothing written: {len(data['cards'])} helpers, {len(data['queries'])} messages", file=sys.stderr
        )
        return 0
    out = args.out or str(HISTORY_FIXTURE)
    Path(out).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}: {len(data['cards'])} helpers, {len(data['queries'])} messages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
