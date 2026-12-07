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


def test_calibrate_is_a_paid_command_and_needs_a_cap_too(monkeypatch):
    import pytest

    reads: list[int] = []

    def balance() -> float:
        reads.append(1)
        return 50.0

    monkeypatch.setattr(run, "fetch_credit_balance", balance)
    with pytest.raises(SystemExit) as exc:
        run.main(["calibrate"])  # defaults to the paid cheap profile
    assert "--max-usd" in str(exc.value)
    assert reads == []


def test_calibrate_refuses_when_the_balance_is_below_the_cap(monkeypatch):
    import pytest

    monkeypatch.setattr(run, "fetch_credit_balance", lambda: 0.5)
    with pytest.raises(SystemExit) as exc:
        run.main(["calibrate", "--max-usd", "2"])
    assert "below the cap" in str(exc.value)
