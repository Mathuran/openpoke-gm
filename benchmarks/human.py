"""A human-paced simulated user: how long a person takes to read a reply, think, and type the next message.

The scripted users of the suites used to send each message the instant the previous turn went quiet, so a
5-turn conversation took seconds and "typing while the assistant is still working" never happened. A
`HumanPacer` puts a realistic gap in front of every follow-up message:

    gap = reading the assistant's last replies + thinking + typing the new text

Numbers are commonly cited averages, kept as editable profile fields (not facts about any one person):
phone typing about 36 words per minute, desktop about 52 (a word is 5 characters), silent reading about 250
words per minute (skimmed when the reply is long), thinking time log-normal with a median that depends on how
much the message asks of the person (an "ok" takes about a second, approving or pushing back takes about six).

Pure and seeded: the same seed gives the same gaps, and `sleep` is injectable so tests run on a fake clock.
`scale` shrinks every gap (0 = instant, the old behaviour).
"""

from __future__ import annotations

import asyncio
import math
import random
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    name: str
    typing_wpm: float  # words per minute, 5 characters a word
    reading_wpm: float = 250.0
    startup: float = 0.5  # seconds between deciding to answer and the first keystroke
    think_median: dict[str, float] = field(default_factory=lambda: {"ack": 1.2, "normal": 3.0, "considered": 6.0})
    think_sigma: float = 0.45  # log-normal spread
    think_floor: float = 0.8
    think_cap: float = 30.0
    typing_jitter: float = 0.2  # each message is typed 80 % to 120 % of the average speed's time


PROFILES: dict[str, Profile] = {
    "phone": Profile("phone", typing_wpm=36.0),
    "desktop": Profile("desktop", typing_wpm=52.0),
}

# Messages that make a person stop and decide: approving an action, pushing back, correcting, a question.
_CONSIDERED = re.compile(
    r"\b(send it|looks good|approve|are you sure|no wait|actually|wrong|you're wrong|agree|confirm|just say|instead|make it)\b|\?\s*$",
    re.I,
)


def message_kind(text: str) -> str:
    """'ack' for a word or two ("ok", "thx", "lol ok thanks"), 'considered' when it asks for a decision, else 'normal'."""

    words = text.split()
    if len(words) <= 3 and not text.rstrip().endswith("?"):
        return "ack"
    if _CONSIDERED.search(text) or len(words) > 18:
        return "considered"
    return "normal"


@dataclass(frozen=True)
class Delay:
    read: float
    think: float
    type: float

    @property
    def total(self) -> float:
        return self.read + self.think + self.type


Sleeper = Callable[[float], Awaitable[None]]


class HumanPacer:
    """Seeded source of human gaps. `scale` multiplies every gap when it is slept (0 = no waiting)."""

    def __init__(self, profile: str = "phone", seed: int = 0, scale: float = 1.0, sleep: Sleeper | None = None) -> None:
        self.profile = PROFILES[profile]
        self.seed = seed
        self.scale = scale
        self._rng = random.Random(seed)
        self._sleep: Sleeper = sleep or asyncio.sleep
        self.log: list[dict[str, float]] = []  # one row per waited message: read, think, type, slept (seconds)

    # ---- the model (no waiting) -------------------------------------------------
    def read_seconds(self, replies: Sequence[str]) -> float:
        words = sum(len(r.split()) for r in replies)
        skim = 0.6 if words > 60 else 1.0  # people skim long replies
        return min(20.0, skim * words / (self.profile.reading_wpm / 60.0))

    def type_seconds(self, text: str) -> float:
        p = self.profile
        base = len(text) / (p.typing_wpm * 5.0 / 60.0)
        return p.startup + base * self._rng.uniform(1.0 - p.typing_jitter, 1.0 + p.typing_jitter)

    def think_seconds(self, kind: str) -> float:
        p = self.profile
        value = self._rng.lognormvariate(math.log(p.think_median[kind]), p.think_sigma)
        return min(p.think_cap, max(p.think_floor, value))

    def delay_before(self, text: str, last_replies: Sequence[str] = (), kind: str | None = None) -> Delay:
        """The gap before sending `text`, after the assistant's `last_replies`. Draws from the seeded generator."""

        return Delay(
            read=self.read_seconds(last_replies),
            think=self.think_seconds(kind or message_kind(text)),
            type=self.type_seconds(text),
        )

    # ---- waiting -----------------------------------------------------------------
    async def wait(self, text: str, last_replies: Sequence[str] = (), kind: str | None = None) -> Delay:
        delay = self.delay_before(text, last_replies, kind)
        slept = delay.total * self.scale
        self.log.append(
            {"read": delay.read, "think": delay.think, "type": delay.type, "slept": slept, "chars": len(text)}
        )
        if slept > 0:
            await self._sleep(slept)
        return delay

    def summary(self) -> dict[str, float]:
        """What the run's simulated user did, for results.json: messages paced, simulated seconds, observed typing speed."""

        simulated = sum(r["read"] + r["think"] + r["type"] for r in self.log)
        typing = sum(r["type"] - self.profile.startup for r in self.log)
        chars = sum(r["chars"] for r in self.log)
        return {
            "profile": self.profile.name,
            "seed": self.seed,
            "scale": self.scale,
            "messages_paced": len(self.log),
            "simulated_seconds": round(simulated, 1),
            "slept_seconds": round(sum(r["slept"] for r in self.log), 1),
            "min_gap_seconds": round(min((r["read"] + r["think"] + r["type"] for r in self.log), default=0.0), 2),
            "typing_wpm": round(chars / 5.0 / (typing / 60.0), 1) if typing > 0 else 0.0,
        }
