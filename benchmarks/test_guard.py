"""The call guard: output cap, 402 waits, abort on a failing run, loud truncation. No network."""

import asyncio

import pytest

from benchmarks import compat, guard

BudgetExceededError = compat.load(
    "server.openrouter_client.metering:BudgetExceededError", "server.openrouter_client.metering:BudgetExceeded"
)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(guard.asyncio, "sleep", instant)


def make(responses):
    seen = []

    async def post(url, payload, api_key):
        seen.append(dict(payload))
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return guard.CallGuard().wrap(post), seen


OK = {"choices": [{"finish_reason": "stop"}]}


def test_every_call_gets_the_output_cap_unless_it_set_its_own():
    post, seen = make([OK, OK])
    run(post("u", {}, None))
    run(post("u", {"max_tokens": 50}, None))
    assert [p["max_tokens"] for p in seen] == [guard.OUTPUT_TOKEN_CAP, 50]


def test_an_in_flight_402_is_waited_out_and_not_counted_as_a_failure():
    refusal = RuntimeError("OpenRouter request failed (402): in_flight_budget_exhausted")
    post, seen = make([refusal, refusal, OK])
    assert run(post("u", {}, None)) == OK
    assert len(seen) == 3


def test_a_402_that_never_clears_is_raised_after_the_waits():
    refusal = RuntimeError("OpenRouter request failed (402): in_flight_budget_exhausted")
    post, _ = make([refusal] * (len(guard.IN_FLIGHT_WAITS) + 1))
    with pytest.raises(RuntimeError, match="402"):
        run(post("u", {}, None))


def test_a_reply_cut_off_by_the_cap_is_an_error_not_a_quiet_skew():
    post, _ = make([{"choices": [{"finish_reason": "length"}]}])
    with pytest.raises(RuntimeError, match="output cap"):
        run(post("u", {}, None))


def test_a_run_whose_calls_keep_failing_stops_before_spending_more():
    boom = RuntimeError("OpenRouter request failed (500): boom")
    post, seen = make([boom] * guard.ABORT_AFTER_CALLS)
    for _ in range(guard.ABORT_AFTER_CALLS):
        with pytest.raises(RuntimeError):
            run(post("u", {}, None))
    with pytest.raises(BudgetExceededError, match="stopping"):
        run(post("u", {}, None))
    assert len(seen) == guard.ABORT_AFTER_CALLS  # the call after the abort never reached the provider


def test_a_mostly_healthy_run_is_not_aborted():
    errors = [RuntimeError("OpenRouter request failed (500): boom")] * 2
    post, _ = make([*errors, *[OK] * (guard.ABORT_AFTER_CALLS - 2)])
    for i in range(guard.ABORT_AFTER_CALLS):
        try:
            run(post("u", {}, None))
        except RuntimeError:
            assert i < 2
    run(make([OK])[0]("u", {}, None))


def test_waits_are_counted_so_the_report_can_say_which_latencies_they_inflate():
    refusal = RuntimeError("OpenRouter request failed (402): in_flight_budget_exhausted")
    seen = [refusal, refusal, OK]

    async def post(url, payload, api_key):
        item = seen.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    guarded = guard.CallGuard()
    run(guarded.wrap(post)("u", {}, None))
    assert guarded.summary() == {
        "calls": 1,
        "failed": 0,
        "retries": 2,
        "waited_seconds": guard.IN_FLIGHT_WAITS[0] + guard.IN_FLIGHT_WAITS[1],
    }
