import asyncio

from benchmarks import burst_bench


def test_burst_groups_into_one_turn_and_idle_hour_is_free():
    r = asyncio.run(burst_bench.main())
    assert r["burst_on"]["turns"] == 1
    assert r["burst_on"]["events_delivered"] == 10
    assert r["burst_off"]["turns"] > r["burst_on"]["turns"]
    assert r["idle_hour"]["llm_calls"] == 0
