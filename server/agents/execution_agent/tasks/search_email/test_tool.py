"""The search model sees a short preview of each email once; selected emails keep their full text."""

from __future__ import annotations

from server.agents.execution_agent.tasks.search_email import tool


def _result(*ids, text="x" * 10_000):
    return {"status": "success", "messages": [{"id": i, "subject": "s", "clean_text": text} for i in ids]}


def test_long_emails_are_cut_and_short_ones_kept():
    long = tool._preview(_result("a"), set())["messages"][0]["clean_text"]
    assert len(long) < tool.MAX_PREVIEW_CHARS + 30 and long.endswith("(truncated)")
    assert tool._preview(_result("b", text="hi"), set())["messages"][0]["clean_text"] == "hi"


def test_an_email_already_shown_is_not_sent_again():
    first, second = tool._preview(_result("a", "b"), {"a"})["messages"]
    assert first["clean_text"] == "(same email as in an earlier result)"
    assert first["subject"] == "s"
    assert second["clean_text"].startswith("xxx")
