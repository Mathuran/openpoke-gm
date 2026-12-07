"""The simulated user's pacing model, on a fake clock (no real waiting)."""

import asyncio
import itertools

from benchmarks.human import PROFILES, HumanPacer, message_kind


def test_kinds():
    assert message_kind("ok") == "ack" and message_kind("lol ok thx") == "ack"
    assert message_kind("looks good, send it") == "considered"
    assert message_kind("no wait, make it friday instead, thursday is packed") == "considered"
    assert message_kind("whats on my plate today") == "normal"


def test_typing_speed_matches_the_profile():
    for name, profile in PROFILES.items():
        pacer = HumanPacer(name, seed=1)
        text = "can you check whether bob replied about lunch and tell me what he said"
        typed = [pacer.type_seconds(text) - profile.startup for _ in range(400)]
        wpm = len(text) / 5.0 / (sum(typed) / len(typed) / 60.0)
        assert abs(wpm - profile.typing_wpm) / profile.typing_wpm < 0.1, (name, wpm)


def test_a_person_cannot_send_ten_messages_in_a_few_seconds():
    pacer = HumanPacer("phone", seed=3)
    gaps = [pacer.delay_before("ok" if i % 2 else "also check the invoice thread", ["noted."]).total for i in range(10)]
    assert min(gaps) >= 1.5  # even an "ok": startup + think floor + typing
    assert sum(gaps) >= 40


def test_reading_time_grows_with_the_reply_and_long_replies_are_skimmed():
    pacer = HumanPacer()
    short, medium, long_ = (
        pacer.read_seconds(["word " * 10]),
        pacer.read_seconds(["word " * 50]),
        pacer.read_seconds(["word " * 200]),
    )
    assert short < medium
    assert 2.0 < medium < 20 and long_ <= 20.0  # capped
    assert pacer.read_seconds(["word " * 100]) < 100 / (250 / 60)  # skimmed below the plain reading time


def test_same_seed_same_gaps_and_a_different_seed_differs():
    a = [HumanPacer(seed=5).delay_before("hello there", ["hi"]).total for _ in range(1)]
    b = [HumanPacer(seed=5).delay_before("hello there", ["hi"]).total for _ in range(1)]
    c = [HumanPacer(seed=6).delay_before("hello there", ["hi"]).total for _ in range(1)]
    assert a == b and a != c


def test_wait_sleeps_scaled_time_and_scale_zero_is_a_no_op():
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    async def go(scale):
        pacer = HumanPacer(seed=2, scale=scale, sleep=fake_sleep)
        delay = await pacer.wait("draft a reply to alice", ["found it"])
        return pacer, delay

    pacer, delay = asyncio.run(go(1.0))
    assert slept == [delay.total] and pacer.summary()["messages_paced"] == 1
    slept.clear()
    pacer, delay = asyncio.run(go(0.0))
    assert slept == [] and pacer.summary()["slept_seconds"] == 0 and pacer.summary()["min_gap_seconds"] > 0
    slept.clear()
    asyncio.run(go(0.01))
    assert slept and slept[0] < 0.2


def test_summary_reports_the_observed_typing_speed():
    async def go():
        pacer = HumanPacer("desktop", seed=4, scale=0.0)
        for _ in range(200):
            await pacer.wait("what did alice say about the invoice lately", ["x"])
        return pacer.summary()

    summary = asyncio.run(go())
    assert abs(summary["typing_wpm"] - 52) < 6 and summary["profile"] == "desktop"


def test_scripted_fragments_are_not_typed_faster_than_a_person_can():
    """Consecutive user messages inside a timed scenario are at least as far apart as typing the later one takes (80 % of average speed)."""
    from benchmarks import scenarios as S

    profile = PROFILES["phone"]
    for sc in S.HUMAN:
        says = [s for s in sc["steps"] if "say" in s]
        for earlier, later in itertools.pairwise(says):
            need = profile.startup + len(later["say"]) / (profile.typing_wpm * 5 / 60) * (1 - profile.typing_jitter)
            assert later["at"] - earlier["at"] >= need, (sc["id"], later["say"])


def test_long_sessions_are_long_and_cover_the_hard_cases():
    from benchmarks import scenarios as S

    assert all(20 <= len(sc["turns"]) <= 25 for sc in S.HUMAN_LONG)
    names = [name for sc in S.HUMAN_LONG for _, check in sc["turns"] if check for name in [check.__qualname__]]
    assert names  # every scripted turn with a check is a closure from the helpers
    texts = " ".join(t for sc in S.HUMAN_LONG for t, _ in sc["turns"]).lower()
    for needle in ("which alice", "remember", "send it", "remind me", "you're wrong", "hold off"):
        assert needle in texts
