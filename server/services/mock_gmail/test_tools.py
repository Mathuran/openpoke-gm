"""Composio tool behaviour of the mock: drafts, sending, threading, replies, forwards, contacts."""

from __future__ import annotations

import pytest

from server.services.mock_gmail import MockGmail
from server.services.mock_gmail.records import address_of


@pytest.fixture
def alice(mock_gmail: MockGmail) -> str:
    return mock_gmail.correspondent("Alice Chen <alice@acme.test>")


def test_profile(ok, run_tool, mock_gmail: MockGmail) -> None:
    data = ok(run_tool("GMAIL_GET_PROFILE"))
    assert data["emailAddress"] == mock_gmail.user
    assert data["messagesTotal"] == 0


def test_not_connected_raises_like_sdk(mock_gmail: MockGmail) -> None:
    from server.services.gmail.client import execute_gmail_tool

    mock_gmail.auto_connect = False
    with pytest.raises(RuntimeError, match="No connected account"):
        execute_gmail_tool("GMAIL_GET_PROFILE", "someone-else", arguments={})


def test_draft_send_delivers_to_correspondent_and_threads(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    inbound = mock_gmail.deliver(frm=alice, subject="Q4 invoice", text="Please pay invoice #4471", at="-1h")

    draft = ok(
        run_tool(
            "GMAIL_CREATE_EMAIL_DRAFT",
            recipient_email=alice,
            subject="Re: Q4 invoice",
            body="Paid today.\nThanks!",
            thread_id=inbound.thread_id,
        )
    )
    assert draft["id"].startswith("r")
    assert draft["message"]["labelIds"] == ["DRAFT"]
    assert draft["message"]["threadId"] == inbound.thread_id
    assert mock_gmail.wire == [] and len(mock_gmail.drafts()) == 1

    listed = ok(run_tool("GMAIL_LIST_DRAFTS", verbose=True, max_results=10))
    assert [d["id"] for d in listed["drafts"]] == [draft["id"]]
    assert "Paid today." in listed["drafts"][0]["message"]["messageText"]

    sent = ok(run_tool("GMAIL_SEND_DRAFT", draft_id=draft["id"]))
    assert sent["labelIds"] == ["SENT"]
    assert sent["threadId"] == inbound.thread_id
    assert mock_gmail.drafts() == []

    # Alice received it in her own mailbox, threaded with her original message.
    alice_box = mock_gmail.mailbox(alice)
    received = [m for m in alice_box.messages.values() if m.has_label("INBOX")]
    assert len(received) == 1
    original_in_alice = next(m for m in alice_box.messages.values() if m.rfc822_id == inbound.rfc822_id)
    assert received[0].thread_id == original_in_alice.thread_id
    assert received[0].in_reply_to == inbound.rfc822_id
    assert "<br/>" in received[0].html  # plain text bodies are converted to HTML like Composio


def test_draft_with_different_subject_starts_new_thread(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    inbound = mock_gmail.deliver(frm=alice, subject="Q4 invoice", text="Please pay", at="-1h")
    draft = ok(
        run_tool(
            "GMAIL_CREATE_EMAIL_DRAFT",
            recipient_email=alice,
            subject="Totally different",
            body="hi",
            thread_id=inbound.thread_id,
        )
    )
    assert draft["message"]["threadId"] != inbound.thread_id


def test_draft_with_unknown_thread_is_new_thread(ok, run_tool, mock_gmail: MockGmail) -> None:
    data = ok(
        run_tool(
            "GMAIL_CREATE_EMAIL_DRAFT",
            recipient_email="x@ext.test",
            subject="Hi",
            body="b",
            thread_id="ffffffffffffffff",
        )
    )
    assert data["message"]["threadId"] == data["message"]["id"]
    assert any("not found" in w for w in mock_gmail.calls("GMAIL_CREATE_EMAIL_DRAFT")[-1].warnings)


def test_send_draft_errors(ok, run_tool) -> None:
    missing = run_tool("GMAIL_SEND_DRAFT", draft_id="r123")
    assert not missing["successful"] and "not found" in missing["error"]

    no_recipients = ok(run_tool("GMAIL_CREATE_EMAIL_DRAFT", subject="note to self", body="x"))
    result = run_tool("GMAIL_SEND_DRAFT", draft_id=no_recipients["id"])
    assert not result["successful"] and "no recipients" in result["error"]


def test_invalid_address_rejected(run_tool) -> None:
    result = run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email="Alice Chen", subject="s", body="b")
    assert not result["successful"] and "Invalid email address" in result["error"]


def test_delete_draft(ok, run_tool, mock_gmail: MockGmail) -> None:
    draft = ok(run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email="a@b.test", subject="s", body="b"))
    assert ok(run_tool("GMAIL_DELETE_DRAFT", draft_id=draft["id"])) == {"success": True}
    assert mock_gmail.drafts() == []
    assert not run_tool("GMAIL_DELETE_DRAFT", draft_id=draft["id"])["successful"]


def test_reply_to_thread_quotes_and_threads(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    first = mock_gmail.deliver(frm=alice, subject="Lunch?", text="Thursday at noon?", at="-2h")
    follow_up = mock_gmail.reply(as_=alice, to_message=first, text="Or Friday works too", at="-1h")
    assert follow_up.thread_id == first.thread_id

    sent = ok(
        run_tool("GMAIL_REPLY_TO_THREAD", thread_id=first.thread_id, recipient_email=alice, message_body="Friday it is")
    )
    assert sent["threadId"] == first.thread_id
    message = mock_gmail.mailbox().messages[sent["id"]]
    assert message.subject == "Re: Lunch?"
    assert message.in_reply_to == follow_up.rfc822_id  # replies to the latest delivered message
    assert "Friday it is" in message.text and "> Or Friday works too" in message.text
    assert len(mock_gmail.thread(first.thread_id)) == 3


def test_reply_requires_recipient_and_thread(run_tool, mock_gmail: MockGmail, alice: str) -> None:
    first = mock_gmail.deliver(frm=alice, subject="Hi", text="x")
    assert "At least one" in run_tool("GMAIL_REPLY_TO_THREAD", thread_id=first.thread_id, message_body="y")["error"]
    assert "Thread not found" in run_tool("GMAIL_REPLY_TO_THREAD", thread_id="abc123", recipient_email=alice)["error"]


def test_forward_copies_attachments_and_leaves_system(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    invoice = mock_gmail.deliver(
        frm=alice, subject="Invoice", text="attached", attachments=[("inv.pdf", b"%PDF", "application/pdf")]
    )
    sent = ok(
        run_tool("GMAIL_FORWARD_MESSAGE", message_id=invoice.id, recipients=["cfo@corp.test"], additional_text="FYI")
    )
    forwarded = mock_gmail.mailbox().messages[sent["id"]]
    assert forwarded.subject == "Fwd: Invoice"
    assert forwarded.thread_id != invoice.thread_id
    assert [a.filename for a in forwarded.attachments] == ["inv.pdf"]
    assert "---------- Forwarded message ---------" in forwarded.text
    assert [(w.recipients, w.attachment_filenames) for w in mock_gmail.wire] == [(["cfo@corp.test"], ["inv.pdf"])]


def test_forward_with_old_argument_name_fails_schema(run_tool, mock_gmail: MockGmail, alice: str) -> None:
    message = mock_gmail.deliver(frm=alice, subject="x", text="y")
    result = run_tool("GMAIL_FORWARD_MESSAGE", message_id=message.id, recipient_email="cfo@corp.test")
    assert not result["successful"]
    assert "recipients" in result["error"]


def test_bcc_hidden_from_recipients(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    bob = mock_gmail.correspondent("bob@example.test")
    draft = ok(run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email=alice, bcc=[bob], subject="s", body="b"))
    ok(run_tool("GMAIL_SEND_DRAFT", draft_id=draft["id"]))
    for correspondent in (alice, bob):
        received = next(iter(mock_gmail.mailbox(correspondent).messages.values()))
        assert received.bcc == []
    sent = mock_gmail.messages("in:sent")[0]
    assert [address_of(b) for b in sent.bcc] == [bob]


def test_fetch_pagination_and_modes(ok, run_tool, mock_gmail: MockGmail) -> None:
    for i in range(5):
        mock_gmail.deliver(frm="n@news.test", subject=f"Issue {i}", text="body", at=f"-{5 - i}h")
    page1 = ok(run_tool("GMAIL_FETCH_EMAILS", query="from:news.test", max_results=2))
    assert [m["subject"] for m in page1["messages"]] == ["Issue 4", "Issue 3"]
    assert page1["resultSizeEstimate"] == 5 and page1["nextPageToken"]
    page2 = ok(run_tool("GMAIL_FETCH_EMAILS", query="from:news.test", max_results=2, page_token=page1["nextPageToken"]))
    assert [m["subject"] for m in page2["messages"]] == ["Issue 2", "Issue 1"]

    mismatched = run_tool("GMAIL_FETCH_EMAILS", query="other", max_results=2, page_token=page1["nextPageToken"])
    assert not mismatched["successful"] and "pageToken" in mismatched["error"]

    ids = ok(run_tool("GMAIL_FETCH_EMAILS", query="from:news.test", max_results=10, ids_only=True))
    assert set(ids["messages"][0]) == {"messageId", "threadId"}
    lean = ok(run_tool("GMAIL_FETCH_EMAILS", query="from:news.test", max_results=1, verbose=False))
    assert "payload" not in lean["messages"][0] and "messageText" not in lean["messages"][0]
    default = ok(run_tool("GMAIL_FETCH_EMAILS", query="from:news.test"))
    assert len(default["messages"]) == 1  # Composio's max_results default is 1


def test_unknown_arguments_strict_vs_lenient(run_tool, mock_gmail: MockGmail) -> None:
    strict = run_tool("GMAIL_FETCH_EMAILS", query="x", format="full")
    assert not strict["successful"] and "Unknown arguments: format" in strict["error"]
    mock_gmail.strict = False
    lenient = run_tool("GMAIL_FETCH_EMAILS", query="x", format="full")
    assert lenient["successful"]
    assert "format" in mock_gmail.calls()[-1].warnings[0]


def test_contacts_and_people(ok, run_tool, mock_gmail: MockGmail, alice: str) -> None:
    mock_gmail.add_contact("Carol Nguyen <carol@partner.test>", phone="+1 555 0100", organization="Partner Labs")
    mock_gmail.deliver(frm=alice, subject="hello", text="x")

    contacts = ok(run_tool("GMAIL_GET_CONTACTS", include_other_contacts=True))
    assert contacts["regularContactsCount"] == 1 and contacts["otherContactsCount"] == 1
    emails = {p["emailAddresses"][0]["value"] for p in contacts["connections"]}
    assert emails == {"carol@partner.test", "alice@acme.test"}

    found = ok(run_tool("GMAIL_SEARCH_PEOPLE", query="car"))
    assert [r["person"]["names"][0]["displayName"] for r in found["results"]] == ["Carol Nguyen"]
    others_only = ok(run_tool("GMAIL_SEARCH_PEOPLE", query="alice", other_contacts=True))
    assert others_only["results"][0]["person"]["emailAddresses"][0]["value"] == "alice@acme.test"

    me = ok(run_tool("GMAIL_GET_PEOPLE"))
    assert me["people_data"]["resourceName"] == "people/me"
    others = ok(run_tool("GMAIL_GET_PEOPLE", other_contacts=True))
    assert others["other_contacts"]["totalSize"] == 1


def test_user_actions_and_self_send(ok, run_tool, mock_gmail: MockGmail) -> None:
    message = mock_gmail.deliver(frm="x@ext.test", subject="s", text="t")
    mock_gmail.mark(message, read=True, starred=True, archived=True, add_labels=["Receipts"])
    labels = mock_gmail.mailbox().messages[message.id].label_ids
    assert "UNREAD" not in labels and "INBOX" not in labels and "STARRED" in labels
    assert mock_gmail.messages("label:receipts")[0].id == message.id

    draft = ok(run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email=mock_gmail.user, subject="note", body="to self"))
    sent = ok(run_tool("GMAIL_SEND_DRAFT", draft_id=draft["id"]))
    assert set(sent["labelIds"]) == {"SENT", "INBOX"}


def test_snapshot_restore_and_persistence(tmp_path, clock) -> None:
    path = tmp_path / "mock.json"
    first = MockGmail(clock=clock, state_path=path)
    first.deliver(frm="a@ext.test", subject="persisted", text="x")
    snapshot = first.store.snapshot()

    second = MockGmail(clock=clock, state_path=path)
    assert [m.subject for m in second.messages()] == ["persisted"]

    second.reset()
    assert second.messages() == []
    second.store.restore(snapshot)
    assert [m.subject for m in second.messages()] == ["persisted"]


def _wait_for(predicate, timeout: float = 3.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_audit_survives_a_restart(tmp_path, clock) -> None:
    import json

    from server.utils.turn_context import turn_scope

    path = tmp_path / "mock.json"
    first = MockGmail(clock=clock, state_path=path)
    first.deliver(frm="Alice <alice@acme.test>", subject="Q4 invoice", text="x")
    with turn_scope("t_1"):
        first.execute("GMAIL_FETCH_EMAILS", "u1", {"query": "subject:invoice"})  # read-only: throttled save
    first.execute("GMAIL_NOT_A_TOOL", "u1", {})
    live = first.calls()
    assert [e.slug for e in live] == ["GMAIL_FETCH_EMAILS", "GMAIL_NOT_A_TOOL"]
    assert live[0].turn == "t_1" and live[0].data is not None
    assert _wait_for(lambda: len(json.loads(path.read_text()).get("audit", [])) == 2)

    second = MockGmail(clock=clock, state_path=path)
    restored = second.calls()
    assert [(e.id, e.slug, e.arguments, e.successful, e.turn) for e in restored] == [
        (e.id, e.slug, e.arguments, e.successful, e.turn) for e in live
    ]
    assert restored[1].error and "not implemented" in restored[1].error
    assert second.calls("GMAIL_FETCH_EMAILS")[0].data is None  # only a preview survives
    assert "Q4 invoice" in second.audit_records()[0].data_preview

    second.clear_audit()
    assert second.calls() == [] and json.loads(path.read_text())["audit"] == []
    assert [m.subject for m in second.messages()] == ["Q4 invoice"]  # mail is untouched


def test_persisted_audit_keeps_the_last_entries(tmp_path, clock, monkeypatch) -> None:
    from server.services.mock_gmail import service

    monkeypatch.setattr(service, "AUDIT_CAP", 3)
    mock = MockGmail(clock=clock, state_path=tmp_path / "mock.json")
    for i in range(5):
        mock.execute("GMAIL_FETCH_EMAILS", "u1", {"query": f"q{i}"})
    assert [r.arguments["query"] for r in mock.audit_records()] == ["q2", "q3", "q4"]
    assert len(mock.calls()) == 5  # the in-process list (benchmark harness slices it) is unchanged


def test_update_draft_edits_in_place_and_keeps_what_is_left_out(mock_gmail, run_tool) -> None:
    alice = mock_gmail.correspondent("Alice Chen <alice@acme.test>")
    draft_id = run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email=alice, subject="Plans", body="Thursday?")["data"][
        "id"
    ]

    assert run_tool("GMAIL_UPDATE_DRAFT", draft_id=draft_id, body="Friday?")["successful"]

    drafts = run_tool("GMAIL_LIST_DRAFTS", verbose=True, max_results=10)["data"]["drafts"]
    assert [d["id"] for d in drafts] == [draft_id]
    message = drafts[0]["message"]
    assert "Friday?" in message["messageText"] and "Thursday?" not in message["messageText"]
    assert message["subject"] == "Plans" and "alice@acme.test" in message["to"]
    assert not run_tool("GMAIL_UPDATE_DRAFT", draft_id="r-missing", body="x")["successful"]
