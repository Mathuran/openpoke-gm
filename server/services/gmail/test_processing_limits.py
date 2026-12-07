"""One hostile or merely huge mail must not freeze the server or the classifier's prompt (review S2-05)."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from server.services.gmail import importance_classifier as ic
from server.services.gmail import processing
from server.services.gmail.processing import MAX_BODY_CHARS, EmailTextCleaner, ProcessedEmail

# Before the fix these took 3 to 90 seconds; they take a fraction of a second now. The limit is generous for slow CI.
SECONDS = 3.0


@pytest.fixture
def cleaner() -> EmailTextCleaner:
    return EmailTextCleaner(max_url_length=60)


def _clean_in_time(cleaner: EmailTextCleaner, message: dict[str, str]) -> str:
    started = time.perf_counter()
    cleaned = cleaner.clean_email_content(message)
    assert time.perf_counter() - started < SECONDS
    return cleaned


@pytest.mark.parametrize(
    "phrase",
    ["Unsubscribe ", "[Image: ", "Image: ", "Alt text: ", "View this email in your browser ", "© 2024 ", "<image>"],
)
def test_a_long_line_of_a_noise_phrase_is_cleaned_quickly(cleaner: EmailTextCleaner, phrase: str) -> None:
    body = phrase * (5 * MAX_BODY_CHARS // len(phrase))  # five times the cap: the cap is what keeps it quick
    cleaned = _clean_in_time(cleaner, {"textBody": body})
    assert len(cleaned) <= MAX_BODY_CHARS


def test_a_mail_with_thousands_of_links_is_cleaned_quickly(cleaner: EmailTextCleaner) -> None:
    html = "<p>" + "<a href='http://x.test/a'>link</a> " * 30_000 + "</p>"
    cleaned = _clean_in_time(cleaner, {"htmlBody": html})
    assert "link" in cleaned and len(cleaned) <= MAX_BODY_CHARS


def test_the_start_of_a_long_mail_is_kept(cleaner: EmailTextCleaner) -> None:
    cleaned = _clean_in_time(cleaner, {"textBody": "Your code is 482913.\n" + "filler " * 100_000})
    assert cleaned.startswith("Your code is 482913.")


def test_noise_lines_are_still_removed_even_with_a_long_tracking_url(cleaner: EmailTextCleaner) -> None:
    url = "https://track.example.test/" + "a" * 600
    text = f"Hello\nView this email in your browser ({url})\nThe invoice is attached.\n[Image: logo]\nBye"
    assert cleaner.post_process_text(text) == "Hello\nThe invoice is attached.\n\nBye"


def test_the_cap_is_applied_before_any_cleaning(monkeypatch: pytest.MonkeyPatch, cleaner: EmailTextCleaner) -> None:
    seen: list[int] = []

    def record(text: str) -> str:
        seen.append(len(text))
        return text

    monkeypatch.setattr(cleaner, "post_process_text", record)
    cleaner.clean_email_content({"textBody": "x" * (MAX_BODY_CHARS + 5_000)})
    assert seen == [MAX_BODY_CHARS]
    assert processing.MAX_BODY_CHARS == MAX_BODY_CHARS


def _email(text: str) -> ProcessedEmail:
    return ProcessedEmail(
        id="m1",
        thread_id=None,
        query="q",
        subject="s",
        sender="a@b.test",
        recipient="me@x.test",
        timestamp=datetime.now(UTC),
        label_ids=[],
        clean_text=text,
        has_attachments=False,
        attachment_count=0,
        attachment_filenames=[],
    )


def test_the_classifier_prompt_has_a_bounded_body() -> None:
    long = ic._format_email_payload(_email("y" * 500_000))
    assert len(long) < ic.MAX_CLASSIFIED_BODY_CHARS + 1_000
    assert "the rest of the mail is left out" in long

    short = ic._format_email_payload(_email("Your code is 482913."))
    assert short.endswith("Your code is 482913.")
