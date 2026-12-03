"""OpenPoke's real Gmail code paths (agent tools, email search, watcher) running against the mock."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

import pytest

from server.agents.execution_agent.tasks.search_email import tool as search_tool
from server.agents.execution_agent.tools import gmail as gmail_tools
from server.services.gmail import importance_watcher
from server.services.gmail.client import get_active_gmail_user_id
from server.services.mocked_gmail import MockGmail
from server.services.gmail.seen_store import GmailSeenStore


class _NullJournal:
    def __init__(self) -> None:
        self.actions: List[str] = []

    def record_action(self, agent_name: str, description: str) -> None:
        self.actions.append(description)


@pytest.fixture(autouse=True)
def _no_disk_journal(monkeypatch):
    """Agent tools journal to server/data; keep tests away from the real files."""

    journal = _NullJournal()
    monkeypatch.setattr(gmail_tools, "_LOG_STORE", journal)
    monkeypatch.setattr(search_tool, "_LOG_STORE", journal)
    return journal


@pytest.fixture
def alice(mock_gmail: MockGmail) -> str:
    return mock_gmail.persona("Alice Chen <alice@acme.test>")


def test_agent_draft_confirm_send_flow(mock_gmail: MockGmail, alice: str) -> None:
    inbound = mock_gmail.deliver(frm=alice, subject="Contract review", text="Can you review by Friday?")

    draft = gmail_tools.gmail_create_draft(
        recipient_email=alice, subject="Re: Contract review", body="Yes, I'll send notes Thursday.", thread_id=inbound.thread_id
    )
    assert draft["successful"], draft["error"]
    assert mock_gmail.calls("GMAIL_SEND_DRAFT") == []  # nothing goes out at draft time

    listed = gmail_tools.gmail_list_drafts(max_results=5, verbose=True)
    assert listed["data"]["drafts"][0]["id"] == draft["data"]["id"]

    sent = gmail_tools.gmail_execute_draft(draft_id=draft["data"]["id"])
    assert sent["successful"], sent["error"]
    assert any("Thursday" in (m.text or "") for m in mock_gmail.messages(owner=alice))


def test_agent_reply_lands_in_persona_thread(mock_gmail: MockGmail, alice: str) -> None:
    inbound = mock_gmail.deliver(frm=alice, subject="Lunch?", text="Thursday?")
    result = gmail_tools.gmail_reply_to_thread(thread_id=inbound.thread_id, recipient_email=alice, message_body="Thursday works")
    assert result["successful"], result["error"]

    # Alice replies back; it threads with the original in the user's mailbox.
    sent = mock_gmail.mailbox().messages[result["data"]["id"]]
    answer = mock_gmail.reply(as_=alice, to_message=sent, text="See you then")
    assert answer.thread_id == inbound.thread_id
    assert [m.subject for m in mock_gmail.thread(inbound.thread_id)] == ["Lunch?", "Re: Lunch?", "Re: Lunch?"]


def test_agent_forward_uses_current_composio_arguments(mock_gmail: MockGmail, alice: str) -> None:
    message = mock_gmail.deliver(frm=alice, subject="Invoice", text="attached", attachments=[("inv.pdf", b"%PDF")])
    result = gmail_tools.gmail_forward_email(message_id=message.id, recipient_email="ap@corp.test", additional_text="Please pay")
    assert result["successful"], result["error"]  # strict mode: would fail with the old `recipient_email` argument
    assert mock_gmail.wire[-1].recipients == ["ap@corp.test"]


def test_agent_contact_tools(mock_gmail: MockGmail, alice: str) -> None:
    mock_gmail.add_contact("Carol Nguyen <carol@partner.test>")
    found = gmail_tools.gmail_search_people(query="carol", page_size=5)
    assert found["successful"], found["error"]  # strict mode: would fail with the old camelCase pageSize
    assert found["data"]["results"][0]["person"]["emailAddresses"][0]["value"] == "carol@partner.test"
    assert gmail_tools.gmail_get_contacts(include_other_contacts=True)["successful"]
    assert gmail_tools.gmail_get_people()["successful"]


def test_agent_tools_report_not_connected(mock_gmail: MockGmail, monkeypatch) -> None:
    from server.services.gmail import client

    monkeypatch.setattr(client, "_ACTIVE_USER_ID", None)
    assert "not connected" in gmail_tools.gmail_list_drafts()["error"]


async def test_email_search_parses_every_mime_shape(mock_gmail: MockGmail, alice: str) -> None:
    mock_gmail.deliver(
        frm=alice,
        subject="Invoice with PDF",
        text="Plain part: invoice 4471",
        html="<p>HTML part: invoice <b>4471</b></p>",
        attachments=[("invoice.pdf", b"%PDF")],
    )
    mock_gmail.deliver(frm="news@weekly.test", subject="Newsletter", html="<p>Only HTML about invoice tips</p>", category="promotions")
    mock_gmail.deliver(frm="bot@ci.test", subject="CI invoice job", text="Only plain text invoice job")

    result = await search_tool._perform_search(
        arguments={"query": "invoice", "max_results": 10},
        queries=[],
        emails={},
        composio_user_id=get_active_gmail_user_id(),
    )
    assert result.status == "success", result.error  # strict mode: no stray format/metadata_headers args
    texts = {m.subject: m.clean_text for m in result.messages}
    # multipart/mixed > multipart/alternative used to come back empty
    assert "HTML part: invoice" in texts["Invoice with PDF"]  # HTML part preferred, like before
    assert "invoice tips" in texts["Newsletter"]
    assert texts["CI invoice job"] == "Only plain text invoice job"
    assert {m.subject: m.attachment_filenames for m in result.messages}["Invoice with PDF"] == ["invoice.pdf"]


async def test_watcher_surfaces_only_new_important_mail(mock_gmail: MockGmail, clock, tmp_path, monkeypatch) -> None:
    clock.set(datetime.now(timezone.utc))  # the watcher reads the real clock
    mock_gmail.deliver(frm="old@ext.test", subject="Already here", text="before the watcher started")
    mock_gmail.deliver(frm="ancient@ext.test", subject="URGENT but old", text="x", at="-30m")

    classified: List[str] = []
    surfaced: List[str] = []

    async def fake_classifier(email):
        classified.append(email.subject)
        return f"Important: {email.subject}" if "URGENT" in email.subject else None

    monkeypatch.setattr(importance_watcher, "classify_email_importance", fake_classifier)
    watcher = importance_watcher.ImportantEmailWatcher(
        poll_interval_seconds=60,
        lookback_minutes=10,
        seen_store=GmailSeenStore(tmp_path / "seen.json"),
    )

    async def capture(summary: str) -> None:
        surfaced.append(summary)

    monkeypatch.setattr(watcher, "_dispatch_summary", capture)

    await watcher._poll_once()  # warm-up: existing mail is marked seen, nothing surfaced
    assert classified == [] and surfaced == []

    # New mail arrives after the previous poll. Timestamps have 1s resolution (as in Gmail),
    # so arrivals in the same second as a poll would count as "aged".
    clock.set(datetime.now(timezone.utc) + timedelta(seconds=2))
    mock_gmail.deliver(frm="ops@corp.test", subject="URGENT: prod is down", text="pager")
    mock_gmail.deliver(frm="news@weekly.test", subject="Weekly digest", text="links", category="promotions")
    await watcher._poll_once()
    assert sorted(classified) == ["URGENT: prod is down", "Weekly digest"]
    assert surfaced == ["Important: URGENT: prod is down"]

    await watcher._poll_once()  # nothing new
    assert len(classified) == 2 and len(surfaced) == 1

    query = mock_gmail.calls("GMAIL_FETCH_EMAILS")[-1].arguments["query"]
    assert query.startswith("label:INBOX after:") and "newer_than" not in query
