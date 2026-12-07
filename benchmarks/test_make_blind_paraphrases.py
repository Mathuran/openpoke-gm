import asyncio
import json

import httpx
import pytest

from benchmarks import make_blind_paraphrases as mbp
from benchmarks import ranker_bench as rb


def test_dry_run_prints_prompts_and_cost_without_network(monkeypatch, capsys, tmp_path):
    async def boom(*a, **k):
        raise AssertionError("dry run must not call the API")

    monkeypatch.setattr(mbp, "_openrouter_call", boom)
    monkeypatch.setattr(httpx.AsyncClient, "post", boom)
    out_path = tmp_path / "out.json"
    assert mbp.main(["--dry-run", "--out", str(out_path)]) == 0
    out = capsys.readouterr().out
    assert "dry run; nothing sent" in out and "$" in out
    assert not out_path.exists()


def test_prompts_never_contain_card_text():
    records = {r.name: r for n in rb.SIZES for r in rb.build_directory(n)[0]}
    for t in rb.paraphrase_targets():
        topic, person, city = t["key"].split("|")
        prompt = mbp.prompt_for(t).lower()
        card = records[f"{topic.title()} {person} {city}"]
        assert topic not in prompt
        assert card.description.lower() not in prompt and card.summary.lower() not in prompt
        assert not any(alias in prompt.split() for alias in card.aliases)


def test_generate_with_fake_model_writes_a_loadable_fixture(tmp_path):
    async def fake(model, system, user):
        return {
            "choices": [{"message": {"content": '"any news on that?"'}}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 10},
        }

    targets = rb.paraphrase_targets(sizes=(50,))
    fixture = asyncio.run(mbp.generate(targets, "example/model", (0.1, 0.5), max_usd=1.0, call=fake))
    path = tmp_path / "blind.json"
    path.write_text(json.dumps(fixture))
    blind = rb.load_paraphrases(path)
    assert set(blind["paraphrases"]) == {t["key"] for t in targets}
    assert set(blind["paraphrases"].values()) == {"any news on that?"}
    rb.build_directory(50, paraphrases=blind["paraphrases"])  # covers every N = 50 task


def test_generate_stops_before_the_cap():
    async def fake(model, system, user):
        return {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 10**6, "completion_tokens": 0}}

    with pytest.raises(RuntimeError, match="cap"):
        asyncio.run(mbp.generate(rb.paraphrase_targets(sizes=(50,)), "m", (0.1, 0.5), max_usd=0.15, call=fake))


def test_paid_run_needs_a_cap_and_a_price():
    with pytest.raises(SystemExit):
        mbp.main([])
    with pytest.raises(SystemExit):
        mbp.main(["--model", "unknown/model", "--dry-run"])
