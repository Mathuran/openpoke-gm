"""A request to "draft" must not reach a tool that sends: the prompt and the tool descriptions say which tools send."""

from pathlib import Path

from server.agents.execution_agent.tools.registry import build_tool_schemas

PROMPT = (Path(__file__).parent / "system_prompt.md").read_text(encoding="utf-8")
SENDING = ("gmail_reply_to_thread", "gmail_forward_email", "gmail_execute_draft")
SAVING = ("gmail_create_draft", "gmail_update_draft")


def descriptions():
    return {s["function"]["name"]: s["function"]["description"] for s in build_tool_schemas()}


def test_every_tool_that_sends_says_so_and_the_draft_tools_do_not():
    d = descriptions()
    for name in SENDING:
        assert "immediately" in d[name], (name, d[name])
    for name in SAVING:
        assert "immediately" not in d[name] and "send" not in d[name].lower(), (name, d[name])


def test_the_prompt_sends_draft_replies_to_create_draft_and_edits_to_update_draft():
    assert "gmail_reply_to_thread and gmail_forward_email send immediately" in PROMPT
    assert "gmail_create_draft with the thread_id" in PROMPT
    assert "gmail_update_draft" in PROMPT and "never leave two drafts of the same email" in PROMPT


def test_reply_tool_points_to_create_draft_with_thread_id():
    assert "gmail_create_draft with the thread_id" in descriptions()["gmail_reply_to_thread"]
