"""--model sets every role except search, which keeps its Settings default; --search-model overrides that."""

from types import SimpleNamespace

from benchmarks.run import ROLES, apply_models


def settings():
    return SimpleNamespace(**dict.fromkeys(ROLES, "default"))


def test_search_model_changes_only_the_search_role():
    s = settings()
    models = apply_models(s, "sonnet", "haiku")
    assert models["execution_agent_search"] == "haiku"
    assert {v for k, v in models.items() if k != "execution_agent_search"} == {"sonnet"}


def test_model_leaves_the_search_role_on_its_default():
    models = apply_models(settings(), "sonnet")
    assert models["execution_agent_search"] == "default"
    assert {v for k, v in models.items() if k != "execution_agent_search"} == {"sonnet"}
    assert set(apply_models(settings(), None).values()) == {"default"}
