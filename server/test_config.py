"""`env()`: the canonical variable wins, the legacy spelling still works, and the rename is noted once."""

from __future__ import annotations

import logging

import pytest

from server import config


@pytest.fixture(autouse=True)
def _fresh_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_LEGACY_NOTED", set())
    for name in ("OPENPOKE_TEST_VALUE", "TEST_VALUE"):
        monkeypatch.delenv(name, raising=False)


def test_the_default_applies_when_neither_name_is_set() -> None:
    assert config.env("OPENPOKE_TEST_VALUE", "fallback", legacy="TEST_VALUE") == "fallback"


def test_the_legacy_name_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_VALUE", "old")
    assert config.env("OPENPOKE_TEST_VALUE", "fallback", legacy="TEST_VALUE") == "old"


def test_the_canonical_name_wins_over_the_legacy_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_VALUE", "old")
    monkeypatch.setenv("OPENPOKE_TEST_VALUE", "new")
    assert config.env("OPENPOKE_TEST_VALUE", legacy="TEST_VALUE") == "new"


def test_using_the_legacy_name_is_noted_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("TEST_VALUE", "old")
    with caplog.at_level(logging.WARNING, logger=config.__name__):
        config.env("OPENPOKE_TEST_VALUE", legacy="TEST_VALUE")
        config.env("OPENPOKE_TEST_VALUE", legacy="TEST_VALUE")
    assert [r.getMessage() for r in caplog.records] == ["environment variable has been renamed"]


def test_an_empty_value_is_a_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPOKE_TEST_VALUE", "")
    assert config.env("OPENPOKE_TEST_VALUE", "fallback") == ""
