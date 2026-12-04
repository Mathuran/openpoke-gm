from benchmarks import ranker_bench as rb


def test_roster_and_queries_are_deterministic_and_labelled():
    r1, q1 = rb.build_roster(50)
    r2, q2 = rb.build_roster(50)
    assert [r.name for r in r1] == [r.name for r in r2] and q1 == q2
    assert len(r1) == 50 and len(q1) == 80
    assert {q["kind"] for q in q1} == {"exact", "paraphrase", "new"}
    assert len({r.name for r in r1}) == 50


def test_aliases_help_paraphrase_recall():
    records, queries = rb.build_roster(200)
    plain = rb.evaluate(rb.strip_aliases(records), queries)
    aliased = rb.evaluate(records, queries)
    assert aliased["recall@8 paraphrase"] > plain["recall@8 paraphrase"]
    assert aliased["recall@8"] >= 0.9


def test_recall_at_50_is_the_stage1_ceiling():
    records, queries = rb.build_roster(200)
    for m in (rb.evaluate(rb.strip_aliases(records), queries), rb.evaluate(records, queries)):
        assert m["recall@50"] >= m["recall@8"]
        assert m["recall@50 paraphrase"] >= m["recall@8 paraphrase"]
        # a hit in the top 8 is always a hit in the top 50 (same sort, longer prefix)
        assert all(b or not a for a, b in zip(m["hits"]["@8"], m["hits"]["@50"]))
    records, queries = rb.build_roster(50)  # at N = 50 the top 50 is the whole roster
    assert rb.evaluate(rb.strip_aliases(records), queries)["recall@50"] == 1.0


def test_working_set_uses_fewer_tokens_at_scale():
    records, _ = rb.build_roster(1000)
    old, new = rb.prompt_tokens(records)
    assert new < old
