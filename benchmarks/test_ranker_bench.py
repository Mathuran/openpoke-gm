import pytest

from benchmarks import ranker_bench as rb
from server.openrouter_client.metering import METER
from server.services.execution.ranker import tokenize


def test_directory_and_queries_are_deterministic_and_labelled():
    r1, q1 = rb.build_directory(50)
    r2, q2 = rb.build_directory(50)
    assert [r.name for r in r1] == [r.name for r in r2] and q1 == q2
    assert len(r1) == 50 and len(q1) == 80
    assert {q["kind"] for q in q1} == {"exact", "paraphrase", "new"}
    assert len({r.name for r in r1}) == 50


def test_paraphrases_share_no_card_or_alias_tokens():
    # Same-author paraphrases must not be solvable by word overlap: apart from the person's
    # name, no token may appear in any card (aliases included). Before this, every paraphrase
    # carried a nickname that was also an alias, so bm25+aliases scored 1.00 by construction.
    records, queries = rb.build_directory(1000)
    card_tokens = set()
    for r in records:
        card_tokens.update(tokenize(r.card_text()))
    for q in queries:
        if q["kind"] != "paraphrase":
            continue
        person = q["key"].split("|")[1].lower()
        assert set(tokenize(q["text"])) & card_tokens <= {person}, q["text"]


def test_aliases_help_only_when_the_user_says_an_alias_word():
    records, _ = rb.build_directory(200)
    target = records[0]
    alias_word = target.aliases[0]
    person = target.name.split()[1]
    queries = [
        {"text": f"how is the {alias_word} for {person} going?", "expected": target.name, "kind": "exact"},
        {"text": "unrelated tattoo booking", "expected": None, "kind": "new"},
    ]
    plain = rb.evaluate(rb.strip_aliases(records), queries)
    aliased = rb.evaluate(records, queries)
    assert aliased["hits"]["@8"] == [True]
    assert aliased["recall@8"] >= plain["recall@8"]


def test_new_queries_include_near_misses_that_share_card_words():
    records, queries = rb.build_directory(200)
    card_tokens = set()
    for r in records:
        card_tokens.update(tokenize(r.card_text()))
    near = [q for q in queries if q["kind"] == "new" and q["near_miss"]]
    assert len(near) == 10
    assert all(set(tokenize(q["text"])) & card_tokens for q in near)
    m = rb.evaluate(records, queries)
    assert 0.0 <= m["NEW false-match near-miss"] <= 1.0 and len(m["new_false"]) == 20


def test_recall_at_50_is_the_stage1_ceiling():
    records, queries = rb.build_directory(200)
    for m in (rb.evaluate(rb.strip_aliases(records), queries), rb.evaluate(records, queries)):
        assert m["recall@50"] >= m["recall@8"]
        assert m["recall@50 paraphrase"] >= m["recall@8 paraphrase"]
        # a hit in the top 8 is always a hit in the top 50 (same sort, longer prefix)
        assert all(b or not a for a, b in zip(m["hits"]["@8"], m["hits"]["@50"]))
    records, queries = rb.build_directory(50)  # at N = 50 the top 50 is the whole directory
    assert rb.evaluate(rb.strip_aliases(records), queries)["recall@50"] == 1.0


def test_wilson_interval_matches_known_values():
    lo, hi = rb.wilson(15, 30)  # textbook: 0.5 at n = 30 is about [0.332, 0.668]
    assert abs(lo - 0.3315) < 1e-3 and abs(hi - 0.6685) < 1e-3
    assert rb.wilson(0, 30)[0] == 0.0 and rb.wilson(30, 30)[1] == 1.0
    assert 0.0 < rb.wilson(0, 30)[1] < 0.15 and rb.wilson(30, 30)[0] > 0.85
    lo, hi = rb.wilson(48, 60)  # about 80 queries gives about +-10 points
    assert 0.18 < hi - lo < 0.22


def test_mcnemar_exact_matches_binomial():
    # 0 vs 6 discordant: p = 2 * 0.5**6 = 0.03125
    a = [False] * 6 + [True] * 10
    b = [True] * 6 + [True] * 10
    assert rb.mcnemar_exact(a, b) == (0, 6, 0.03125)
    # 1 vs 4: p = 2 * (C(5,0) + C(5,1)) / 32 = 0.375
    a = [True, False, False, False, False, True]
    b = [False, True, True, True, True, True]
    assert rb.mcnemar_exact(a, b) == (1, 4, 0.375)
    assert rb.mcnemar_exact([True, False], [True, False]) == (0, 0, 1.0)
    assert rb.mcnemar_exact([True] * 3 + [False] * 3, [False] * 3 + [True] * 3)[2] == 1.0


def test_report_flags_non_significant_differences():
    results = rb.run()
    rows = rb.comparisons(results)
    assert {r["metric"] for r in rows} >= {"recall@8", "recall@50", "recall@8 paraphrase", "NEW false-match"}
    text = rb.markdown(results)
    assert "[" in text and "McNemar" in text
    for r in rows:
        assert r["significant"] == (r["p"] < 0.05)
    if any(not r["significant"] and r["a_only"] + r["b_only"] for r in rows):
        assert "not significant" in text


SAMPLE_FIXTURE = """{
 "version": 1,
 "author_model": "example/other-model",
 "generated_at": "2026-12-04T00:00:00+00:00",
 "prompt_template": "...",
 "items": [
  {"key": "invoice|Alice|Tokyo", "intent": "getting a client to pay", "person": "Alice", "city": "Tokyo",
   "text": "  did Alice ever pay us?  "},
  {"key": "lease|Bruno|Oslo", "intent": "paperwork for a flat", "person": "Bruno", "city": "Oslo",
   "text": "hows the flat stuff w bruno"}
 ]
}
"""


def test_load_paraphrases_reads_the_fixture_format(tmp_path):
    path = tmp_path / "blind.json"
    path.write_text(SAMPLE_FIXTURE)
    blind = rb.load_paraphrases(path)
    assert blind["author_model"] == "example/other-model"
    assert blind["paraphrases"] == {
        "invoice|Alice|Tokyo": "did Alice ever pay us?",
        "lease|Bruno|Oslo": "hows the flat stuff w bruno",
    }
    assert rb.load_paraphrases(tmp_path / "absent.json") is None
    assert "blind" in rb.paraphrase_set_label(blind) and "example/other-model" in rb.paraphrase_set_label(blind)
    assert "same-author" in rb.paraphrase_set_label(None)


def test_load_paraphrases_rejects_malformed_items(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"version": 1, "items": [{"key": "no-pipes", "text": "x"}]}')
    with pytest.raises(ValueError):
        rb.load_paraphrases(path)
    path.write_text('{"version": 2, "items": []}')
    with pytest.raises(ValueError):
        rb.load_paraphrases(path)


def test_blind_paraphrases_replace_only_the_paraphrase_text():
    with pytest.raises(ValueError, match="no entry"):  # a partial fixture is an error, not a silent mix
        rb.build_directory(50, paraphrases={"invoice|Alice|Tokyo": "x"})
    keys = [t["key"] for t in rb.paraphrase_targets(sizes=(50,))]
    blind = {k: f"how is the thing with {k.split('|')[1]} going" for k in keys}
    _, same = rb.build_directory(50)
    _, swapped = rb.build_directory(50, paraphrases=blind)
    assert [q["expected"] for q in same] == [q["expected"] for q in swapped]  # same tasks, so paired
    for a, b in zip(same, swapped):
        if a["kind"] == "paraphrase":
            assert b["text"] == blind[a["key"]]
        else:
            assert a == b


def test_run_with_blind_set_labels_and_compares(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "SIZES", (50,))
    keys = [t["key"] for t in rb.paraphrase_targets()]
    blind = {
        "author_model": "example/other-model",
        "path": str(tmp_path / "b.json"),
        "paraphrases": {k: f"any news from {k.split('|')[1]}?" for k in keys},
    }
    text = rb.markdown(rb.run(blind))
    assert "Paraphrase set: blind" in text and "Same-author vs blind" in text
    assert "Paraphrase set: same-author" in rb.markdown(rb.run(None))


def test_paraphrase_targets_carry_intent_not_card_text():
    targets = rb.paraphrase_targets()
    assert 30 <= len(targets) <= 90 and len({t["key"] for t in targets}) == len(targets)
    for t in targets:
        topic = t["key"].split("|")[0]
        assert t["intent"] == rb.INTENTS[topic] and topic not in t["intent"]


def test_working_set_uses_fewer_tokens_at_scale():
    records, _ = rb.build_directory(1000)
    old, new = rb.prompt_tokens(records)
    assert new < old


# --- Jev row ---------------------------------------------------------------------------------------

import asyncio  # noqa: E402

import httpx  # noqa: E402

from server.services.execution import ranker  # noqa: E402
from server.services.models import jev  # noqa: E402


def _reply(probs, cost=0.0001):
    return httpx.Response(
        200,
        json={"answers": {"q": {"type": "choice", "probabilities": probs}}, "usage": {"cost": cost}},
        request=httpx.Request("POST", jev.DECISIONS_URL),
    )


@pytest.fixture
def fake_jev(monkeypatch):
    """An oracle Jev: puts 0.9 on the query's expected agent (or NEW). ``behaviour`` can break it."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("OPENPOKE_JEV", raising=False)
    expected: dict = {}
    behaviour = {"mode": "ok", "calls": 0}

    async def post(self, url, json=None, headers=None, **kw):
        behaviour["calls"] += 1
        if behaviour["mode"] == "timeout":
            raise httpx.ReadTimeout("slow")
        if behaviour["mode"] == "http500":
            return httpx.Response(500, json={}, request=httpx.Request("POST", url))
        options = json["questions"]["q"]["criteria"]
        want = expected.get(json["state"])
        probs = dict.fromkeys(options, 0.0)
        probs[want if want in options else "NEW"] = 0.9
        return _reply(probs)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return expected, behaviour


def _setup(fake, n=200):
    expected, behaviour = fake
    records, queries = rb.build_directory(n)
    texts = [q["text"] for q in queries]
    queries = [
        q for q in queries if texts.count(q["text"]) == 1
    ]  # two paraphrases can share a text; the oracle is keyed by text
    expected.update({q["text"]: q["expected"] for q in queries})
    return records, queries, behaviour


def test_percentile_nearest_rank():
    assert rb.percentile([], 50) == 0.0
    assert rb.percentile([5.0], 95) == 5.0
    assert rb.percentile(list(range(1, 101)), 50) == 50 and rb.percentile(list(range(1, 101)), 95) == 95


def test_meter_records_ok_error_and_timeout_calls(fake_jev):
    records, queries, behaviour = _setup(fake_jev, 50)
    meter = rb.JevMeter()
    q = next(x for x in queries if x["kind"] == "exact")
    with meter.attach():
        asyncio.run(jev.choose("hello", "pick", {"A": "a", "NEW": "n"}))
        behaviour["mode"] = "http500"
        asyncio.run(jev.choose("hello", "pick", {"A": "a"}))
        behaviour["mode"] = "timeout"
        asyncio.run(jev.choose("hello", "pick", {"A": "a"}))
    assert [c["outcome"] for c in meter.calls] == ["ok", "http_500", "timeout"]
    assert meter.calls[0]["cost"] == pytest.approx(0.0001) and meter.spent == pytest.approx(0.0001)
    assert httpx.AsyncClient.post is not None and q  # patched back by the fixture's monkeypatch teardown


def test_attached_meter_takes_over_from_the_shared_meter_and_writes_nothing_to_the_data_dir(
    fake_jev, monkeypatch, tmp_path
):
    """jev reports every call to the shared LLM meter, which writes trace files into the data dir. This tool counts its
    own calls and cap, so while attached the shared meter must be off (and back on afterwards, even after an error)."""

    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(METER, "enabled", True)
    shared_calls_before = len(METER.calls)
    meter = rb.JevMeter()

    with meter.attach():
        assert METER.enabled is False
        asyncio.run(jev.choose("hello", "pick", {"A": "a", "NEW": "n"}))
    assert METER.enabled is True
    assert len(meter.calls) == 1
    assert len(METER.calls) == shared_calls_before
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(RuntimeError), meter.attach():
        raise RuntimeError("the run failed")
    assert METER.enabled is True


def test_jev_oracle_gets_every_query_right_and_stats_add_up(fake_jev):
    records, queries, _ = _setup(fake_jev, 50)
    meter = rb.JevMeter()
    original = ranker.JEV_SKIP_MIN_SCORE
    ranker.JEV_SKIP_MIN_SCORE = float("inf")  # no skip: every query asks Jev
    try:
        with meter.attach():
            res = asyncio.run(rb.evaluate_jev(records, queries, meter, max_usd=1.0))
    finally:
        ranker.JEV_SKIP_MIN_SCORE = original
    h = rb.jev_hits(res)
    assert all(h["@8"]) and all(h["top1"]) and all(h["NEW correct"])
    assert len(h["@8"]) >= 55 and len(h["@8 paraphrase"]) >= 27
    assert len(h["NEW correct unrelated"]) == 10 and len(h["NEW correct near-miss"]) == 10
    assert res["stats"]["jev_asked"] == len(queries) and res["stats"]["jev_skipped_decisive"] == 0
    assert len(meter.calls) == len(queries) and not any(x["fallback"] for x in res["queries"])


def test_r8_skip_is_counted_and_a_skipped_new_query_is_a_false_match(fake_jev, monkeypatch):
    records, queries, _ = _setup(fake_jev, 50)
    meter = rb.JevMeter()
    with meter.attach():
        res = asyncio.run(rb.evaluate_jev(records, queries, meter, max_usd=1.0))
    skipped = [x for x in res["queries"] if x["skipped"]]
    assert skipped, "at N=50 BM25 is decisive for some exact queries (person and city both match)"
    assert res["stats"]["jev_skipped_decisive"] == len(skipped)
    assert len(meter.calls) == res["stats"]["jev_asked"]  # a skipped query makes no HTTP call
    # force every query to look decisive: Jev never runs, so no NEW query can be recognised
    monkeypatch.setattr(ranker, "JEV_SKIP_MIN_SCORE", 0.0)
    monkeypatch.setattr(ranker, "JEV_SKIP_RATIO", 0.0)
    meter2 = rb.JevMeter()
    with meter2.attach():
        res2 = asyncio.run(rb.evaluate_jev(records, queries, meter2, max_usd=1.0))
    assert not meter2.calls and all(x["skipped"] for x in res2["queries"])
    assert not any(rb.jev_hits(res2)["NEW correct"])


def test_failed_jev_falls_back_to_stage1_and_is_counted(fake_jev):
    records, queries, behaviour = _setup(fake_jev, 50)
    behaviour["mode"] = "timeout"
    meter = rb.JevMeter()
    original = ranker.JEV_SKIP_MIN_SCORE
    ranker.JEV_SKIP_MIN_SCORE = float("inf")
    try:
        with meter.attach():
            res = asyncio.run(rb.evaluate_jev(records, queries, meter, max_usd=1.0))
    finally:
        ranker.JEV_SKIP_MIN_SCORE = original
    assert all(x["fallback"] and not x["used_jev"] for x in res["queries"])
    assert all(c["outcome"] == "timeout" for c in meter.calls)
    base = rb.stage1_hits(records, queries)
    assert rb.jev_hits(res)["@8"] == base["@8"]  # same as stage 1 alone
    assert rb.jev_hits(res)["NEW correct"] == base["NEW correct"]


def test_spend_cap_stops_the_run(fake_jev):
    records, queries, _ = _setup(fake_jev, 50)
    meter = rb.JevMeter()
    original = ranker.JEV_SKIP_MIN_SCORE
    ranker.JEV_SKIP_MIN_SCORE = float("inf")
    try:
        with meter.attach(), pytest.raises(rb.SpendCapReachedError):
            asyncio.run(rb.evaluate_jev(records, queries, meter, max_usd=0.0003))  # three calls at $0.0001
    finally:
        ranker.JEV_SKIP_MIN_SCORE = original
    assert len(meter.calls) == 3


def test_run_jev_refuses_when_jev_is_unavailable(monkeypatch):
    monkeypatch.setenv("OPENPOKE_JEV", "off")
    with pytest.raises(SystemExit):
        rb.run_jev(None, 0.1)


def test_run_jev_end_to_end_with_blind_texts_renders_and_pairs(fake_jev, monkeypatch):
    expected, _ = fake_jev
    monkeypatch.setattr(rb, "SIZES", (50,))
    blind = {
        "author_model": "test-model",
        "path": "x/blind.json",
        "paraphrases": {
            t["key"]: f"how is the thing for {t['person']} going, in {t['city']}-ish terms"
            for t in rb.paraphrase_targets((50,))
        },
    }
    for n_queries in (rb.build_directory(50, paraphrases=blind["paraphrases"])[1], rb.build_directory(50)[1]):
        expected.update({q["text"]: q["expected"] for q in n_queries})
    results = rb.run(blind)
    data = rb.run_jev(blind, max_usd=1.0)
    assert set(data["sizes"]) == {"50"} and data["meta"]["http_calls"] > 0
    assert data["meta"]["spent_usd"] == pytest.approx(data["meta"]["http_calls"] * 0.0001)
    assert len(data["sizes"]["50"]["jev"]["same_author_paraphrases"]) == 30
    rb.check_jev_matches(results, data)
    text = rb.jev_markdown(results, data)
    for needle in (rb.JEV_RANKER, rb.JEV_NO_SKIP, "McNemar", "only Jev right", "same-author", "R8 skipped Jev"):
        assert needle in text
    # a different query set must be refused, not silently paired
    data["sizes"]["50"]["jev"]["queries"][0]["text"] = "something else"
    with pytest.raises(SystemExit):
        rb.check_jev_matches(results, data)


def test_ambiguous_count_needs_lookalike_cards_and_no_city():
    records, _ = rb.build_directory(200)
    pair = {}
    for r in records:
        pair.setdefault(tuple(r.name.split(" ")[:2]), []).append(r.name)
    twins = next(v for v in pair.values() if len(v) > 1)
    target = twins[0]
    topic, person, city = target.split(" ")
    vague = {"kind": "paraphrase", "expected": target, "text": f"what about {person}?"}
    precise = {"kind": "exact", "expected": target, "text": f"the {topic} for {person} in {city}"}
    assert rb.ambiguous_count(records, [vague]) == 1
    assert rb.ambiguous_count(records, [precise]) == 0
    assert rb.ambiguous_count(records, [{"kind": "new", "expected": None, "text": "x"}]) == 0


def test_the_ranker_bench_uses_the_one_wilson_interval_of_the_report():
    from benchmarks import report

    assert rb.wilson is report.wilson
