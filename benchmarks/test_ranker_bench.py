from benchmarks import ranker_bench as rb
from server.services.execution.ranker import tokenize


def test_roster_and_queries_are_deterministic_and_labelled():
    r1, q1 = rb.build_roster(50)
    r2, q2 = rb.build_roster(50)
    assert [r.name for r in r1] == [r.name for r in r2] and q1 == q2
    assert len(r1) == 50 and len(q1) == 80
    assert {q["kind"] for q in q1} == {"exact", "paraphrase", "new"}
    assert len({r.name for r in r1}) == 50


def test_paraphrases_share_no_card_or_alias_tokens():
    # Same-author paraphrases must not be solvable by word overlap: apart from the person's
    # name, no token may appear in any card (aliases included). Before this, every paraphrase
    # carried a nickname that was also an alias, so bm25+aliases scored 1.00 by construction.
    records, queries = rb.build_roster(1000)
    card_tokens = set()
    for r in records:
        card_tokens.update(tokenize(r.card_text()))
    for q in queries:
        if q["kind"] != "paraphrase":
            continue
        person = q["key"].split("|")[1].lower()
        assert set(tokenize(q["text"])) & card_tokens <= {person}, q["text"]


def test_aliases_help_only_when_the_user_says_an_alias_word():
    records, _ = rb.build_roster(200)
    target = records[0]
    alias_word = target.aliases[0]
    person = target.name.split()[1]
    queries = [{"text": f"how is the {alias_word} for {person} going?", "expected": target.name, "kind": "exact"},
               {"text": "unrelated tattoo booking", "expected": None, "kind": "new"}]
    plain = rb.evaluate(rb.strip_aliases(records), queries)
    aliased = rb.evaluate(records, queries)
    assert aliased["hits"]["@8"] == [True]
    assert aliased["recall@8"] >= plain["recall@8"]


def test_new_queries_include_near_misses_that_share_card_words():
    records, queries = rb.build_roster(200)
    card_tokens = set()
    for r in records:
        card_tokens.update(tokenize(r.card_text()))
    near = [q for q in queries if q["kind"] == "new" and q["near_miss"]]
    assert len(near) == 10
    assert all(set(tokenize(q["text"])) & card_tokens for q in near)
    m = rb.evaluate(records, queries)
    assert 0.0 <= m["NEW false-match near-miss"] <= 1.0 and len(m["new_false"]) == 20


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
