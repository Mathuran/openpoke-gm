"""The log line shows the ``extra`` fields, so a logged failure says why (review S2-12, S1-08)."""

from __future__ import annotations

import io
import logging

import pytest

from server import logging_config
from server.logging_config import ExtraFormatter


def _format(message: str, **extra: object) -> str:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(ExtraFormatter(logging_config.LOG_FORMAT, logging_config.DATE_FORMAT))
    log = logging.getLogger("test.extra_formatter")
    log.propagate = False
    log.addHandler(handler)
    try:
        log.error(message, extra=extra)
    finally:
        log.removeHandler(handler)
    return stream.getvalue().rstrip("\n")


def test_extra_fields_follow_the_message() -> None:
    line = _format(
        "Importance classification failed", message_id="18c3f", error="OpenRouter request failed (402): no credit"
    )
    assert line.endswith(
        "ERROR - Importance classification failed | message_id=18c3f error=OpenRouter request failed (402): no credit"
    )


def test_a_record_without_extras_is_the_plain_line() -> None:
    assert " | " not in _format("plain message")


def test_standard_record_attributes_are_not_repeated() -> None:
    line = _format("hello", agent_name="Agent")
    assert line.endswith("hello | agent_name=Agent")
    assert "levelname=" not in line and "name=test" not in line


def test_a_value_is_one_line_and_bounded() -> None:
    line = _format("failed", error="first\nsecond", detail="x" * 5_000)
    assert "\n" not in line
    assert "error=first\\nsecond" in line
    assert line.endswith("x" * logging_config.MAX_EXTRA_VALUE_CHARS + "...")


def test_an_exception_traceback_still_follows_the_line() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(ExtraFormatter(logging_config.LOG_FORMAT))
    log = logging.getLogger("test.extra_formatter.exc")
    log.propagate = False
    log.addHandler(handler)
    try:
        try:
            raise ValueError("boom")
        except ValueError:
            log.exception("poll failed", extra={"agent_name": "A"})
    finally:
        log.removeHandler(handler)
    out = stream.getvalue()
    assert "poll failed | agent_name=A" in out and "ValueError: boom" in out


def test_configure_logging_installs_the_formatter(monkeypatch: pytest.MonkeyPatch) -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    root.handlers.clear()
    try:
        logging_config.configure_logging()
        assert any(isinstance(h.formatter, ExtraFormatter) for h in root.handlers)
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
