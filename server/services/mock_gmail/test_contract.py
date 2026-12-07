"""Every mock response must validate against Composio's snapshotted output schema."""

from __future__ import annotations

import pytest
from jsonschema import validators

from server.services.mock_gmail import MockGmail
from server.services.mock_gmail.tools import HANDLERS, load_schema


def _assert_matches_output_schema(slug: str, envelope: dict) -> None:
    assert envelope["successful"], envelope["error"]
    schema = load_schema(slug)["output_schema"]
    # Composio reports error=None on success; the schema types it as a string.
    candidate = {k: v for k, v in envelope.items() if not (k == "error" and v is None)}
    validator = validators.validator_for(schema)(schema)
    errors = sorted(validator.iter_errors(candidate), key=lambda e: list(e.path))
    assert not errors, f"{slug}: " + "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:5])


@pytest.fixture
def scenario(mock_gmail: MockGmail, run_tool) -> dict:
    alice = mock_gmail.correspondent("Alice Chen <alice@acme.test>")
    mock_gmail.add_contact("Carol Nguyen <carol@partner.test>", phone="+1 555 0100", organization="Partner Labs")
    inbound = mock_gmail.deliver(
        frm=alice,
        subject="Invoice",
        text="see attached",
        html="<p>see attached</p>",
        attachments=[("inv.pdf", b"%PDF", "application/pdf")],
    )
    draft = run_tool(
        "GMAIL_CREATE_EMAIL_DRAFT", recipient_email=alice, subject="Re: Invoice", body="ok", thread_id=inbound.thread_id
    )
    return {"alice": alice, "inbound": inbound, "draft_id": draft["data"]["id"]}


CALLS = {
    "GMAIL_GET_PROFILE": lambda s: {},
    "GMAIL_FETCH_EMAILS": lambda s: {
        "query": "label:INBOX",
        "max_results": 10,
        "include_payload": True,
        "verbose": True,
    },
    "GMAIL_CREATE_EMAIL_DRAFT": lambda s: {
        "recipient_email": s["alice"],
        "subject": "Hi",
        "body": "b",
        "cc": ["c@ext.test"],
    },
    "GMAIL_LIST_DRAFTS": lambda s: {"verbose": True, "max_results": 10},
    "GMAIL_SEND_DRAFT": lambda s: {"draft_id": s["draft_id"]},
    "GMAIL_UPDATE_DRAFT": lambda s: {"draft_id": s["draft_id"], "body": "better"},
    "GMAIL_GET_DRAFT": lambda s: {"draft_id": s["draft_id"]},
    "GMAIL_DELETE_DRAFT": lambda s: {"draft_id": s["draft_id"]},
    "GMAIL_REPLY_TO_THREAD": lambda s: {
        "thread_id": s["inbound"].thread_id,
        "recipient_email": s["alice"],
        "message_body": "thanks",
    },
    "GMAIL_FORWARD_MESSAGE": lambda s: {
        "message_id": s["inbound"].id,
        "recipients": ["x@ext.test"],
        "additional_text": "fyi",
    },
    "GMAIL_GET_CONTACTS": lambda s: {"include_other_contacts": True},
    "GMAIL_GET_PEOPLE": lambda s: {"other_contacts": True},
    "GMAIL_SEARCH_PEOPLE": lambda s: {"query": "carol"},
}


def test_every_handler_has_a_contract_case() -> None:
    assert set(CALLS) == set(HANDLERS)


@pytest.mark.parametrize("slug", sorted(CALLS))
def test_output_matches_composio_schema(slug: str, scenario: dict, run_tool) -> None:
    _assert_matches_output_schema(slug, run_tool(slug, **CALLS[slug](scenario)))


def test_fetch_message_shape_matches_composio_message_body(scenario: dict, run_tool) -> None:
    message = run_tool("GMAIL_FETCH_EMAILS", query="has:attachment", max_results=1)["data"]["messages"][0]
    assert {
        "messageId",
        "threadId",
        "messageTimestamp",
        "labelIds",
        "subject",
        "sender",
        "to",
        "messageText",
        "preview",
        "attachmentList",
        "payload",
    } <= set(message)
    assert message["messageTimestamp"].endswith("Z")
    payload = message["payload"]
    assert payload["mimeType"] == "multipart/mixed"
    assert [p["mimeType"] for p in payload["parts"]] == ["multipart/alternative", "application/pdf"]
    assert payload["parts"][1]["body"].get("attachmentId")  # attachments are by reference
    assert message["attachmentList"][0]["filename"] == "inv.pdf"
