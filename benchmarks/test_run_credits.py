"""The balance check reads the key from .env, as the server does (it used to see none and skip the cap check)."""

from benchmarks import run


def test_env_file_value(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nOTHER=1\nOPENROUTER_API_KEY='sk-test'\n")
    assert run._env_file_value("OPENROUTER_API_KEY", env) == "sk-test"
    assert run._env_file_value("MISSING", env) is None
    assert run._env_file_value("OPENROUTER_API_KEY", tmp_path / "absent") is None


def test_paid_run_refuses_when_balance_unknown(monkeypatch):
    import pytest

    monkeypatch.setattr(run, "fetch_credit_balance", lambda: None)
    with pytest.raises(SystemExit) as exc:
        run.main(["run", "--profile", "cheap", "--max-usd", "1"])
    assert "not starting a paid run" in str(exc.value)
