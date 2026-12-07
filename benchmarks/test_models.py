"""--model sets every role; --search-model then changes the email search sub-agent only."""

from types import SimpleNamespace

from benchmarks.run import ROLES, apply_models


def settings():
    return SimpleNamespace(**dict.fromkeys(ROLES, "default"))


def test_search_model_changes_only_the_search_role():
    s = settings()
    models = apply_models(s, "sonnet", "haiku")
    assert models["execution_agent_search"] == "haiku"
    assert {v for k, v in models.items() if k != "execution_agent_search"} == {"sonnet"}


def test_without_it_every_role_follows_model():
    assert set(apply_models(settings(), "sonnet").values()) == {"sonnet"}
    assert set(apply_models(settings(), None).values()) == {"default"}
