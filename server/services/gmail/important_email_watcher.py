"""Background watcher that surfaces important Gmail emails proactively."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ...config import data_dir, get_settings
from ...logging_config import logger
from ...utils.timezones import convert_to_user_timezone
from ..runtime_settings import get_watcher_poll_seconds
from .client import execute_gmail_tool, get_active_gmail_user_id
from .importance_classifier import classify_email_importance
from .processing import EmailTextCleaner, ProcessedEmail, parse_gmail_fetch_response
from .seen_store import GmailSeenStore

DEFAULT_LOOKBACK_MINUTES = 10
DEFAULT_MAX_RESULTS = 50
DEFAULT_SEEN_LIMIT = 300
# A mail the classifier could not decide on is tried again on later polls (while it is still in the lookback window),
# up to this many times in all; after that it is marked seen so one unclassifiable mail cannot cost a call per poll.
MAX_CLASSIFY_ATTEMPTS = 5
# The query window is at least one poll interval plus this margin, so a long interval cannot skip mail.
LOOKBACK_MARGIN_SECONDS = 60.0


_DATA_DIR = data_dir()
_DEFAULT_SEEN_PATH = _DATA_DIR / "gmail_seen.json"
# Separate seen-state for the mock backend so mock runs never touch real-mailbox state.
_MOCK_SEEN_PATH = _DATA_DIR / "gmail_seen.mock.json"


def _default_seen_path() -> Path:
    return _MOCK_SEEN_PATH if get_settings().gmail_is_mock else _DEFAULT_SEEN_PATH


class ImportantEmailWatcher:
    """Poll Gmail for recent messages and surface important ones."""

    def __init__(
        self,
        poll_interval_seconds: float | None = None,
        lookback_minutes: int = DEFAULT_LOOKBACK_MINUTES,
        *,
        seen_store: GmailSeenStore | None = None,
    ) -> None:
        # None (the app's watcher): follow the watcher_poll_seconds setting, re-read every cycle.
        self._fixed_poll_interval = poll_interval_seconds
        self._lookback_minutes = lookback_minutes
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        # Set by wake() when a setting changes, so a sleeping watcher re-evaluates its wait at once.
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._owns_seen_store = seen_store is None
        self._seen_store = seen_store or GmailSeenStore(_default_seen_path(), DEFAULT_SEEN_LIMIT)
        self._cleaner = EmailTextCleaner(max_url_length=60)
        self._has_seeded_initial_snapshot = False
        self._last_poll_timestamp: datetime | None = None
        self._classify_attempts: dict[str, int] = {}  # message id -> failed classifications so far
        self._warned_not_connected = False

    @property
    def _poll_interval(self) -> float:
        """Seconds between polls: the constructor override if one was given, else the current setting."""

        if self._fixed_poll_interval is not None:
            return self._fixed_poll_interval
        return get_watcher_poll_seconds()

    def wake(self) -> None:
        """Make a sleeping watcher re-read its poll interval now (call after the setting changes)."""

        loop = self._loop
        if loop is None or loop.is_closed():
            self._wake.set()
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._wake.set()
        else:
            loop.call_soon_threadsafe(self._wake.set)

    def on_backend_changed(self) -> None:
        """The Gmail backend was switched: use that backend's seen-store and warm up again.

        Warm-up marks whatever is already in the new mailbox as seen instead of surfacing it as news."""

        if self._owns_seen_store:
            self._seen_store = GmailSeenStore(_default_seen_path(), DEFAULT_SEEN_LIMIT)
        self._has_seeded_initial_snapshot = False
        self._last_poll_timestamp = None
        self._classify_attempts = {}
        self._warned_not_connected = False
        self.wake()

    # Start the background email polling task
    async def start(self) -> None:
        async with self._lock:
            if self._task and not self._task.done():
                return
            loop = asyncio.get_running_loop()
            self._loop = loop
            self._wake = asyncio.Event()
            self._running = True
            self._has_seeded_initial_snapshot = False
            self._last_poll_timestamp = None
            self._task = loop.create_task(self._run(), name="important-email-watcher")
            logger.info(
                "Important email watcher started",
                extra={"interval_seconds": self._poll_interval, "lookback_minutes": self._lookback_minutes},
            )

    # Stop the background email polling task gracefully
    async def stop(self) -> None:
        async with self._lock:
            self._running = False
            if self._task:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
                finally:
                    self._task = None
                logger.info("Important email watcher stopped")

    async def _run(self) -> None:
        while self._running:
            try:
                await self._poll_once()
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Important email watcher poll failed", extra={"error": str(exc)})
            await self._sleep_until_next_poll(asyncio.get_running_loop().time())

    async def _sleep_until_next_poll(self, started: float) -> None:
        """Wait until ``poll_interval`` has passed since ``started``, re-reading the interval on wake().

        Shortening the interval below the time already waited polls at once; lengthening it extends the wait."""

        loop = asyncio.get_running_loop()
        while self._running:
            self._wake.clear()  # clear first: a wake after this point is seen by the wait below
            remaining = self._poll_interval - (loop.time() - started)
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=remaining)
            except TimeoutError:
                return

    # Poll Gmail once for new messages and classify them for importance
    def _complete_poll(self, user_now: datetime) -> None:
        self._last_poll_timestamp = user_now
        self._has_seeded_initial_snapshot = True

    async def _poll_once(self) -> None:
        poll_started_at = datetime.now(UTC)
        user_now = convert_to_user_timezone(poll_started_at)
        first_poll = not self._has_seeded_initial_snapshot
        previous_poll_timestamp = self._last_poll_timestamp
        # Mail dated before this is "old" and is marked seen without a look. The next poll starts a full interval after
        # the previous one ENDED, so "one interval ago" is the previous poll's end: a mail that arrived while it ran, or
        # that Gmail had not indexed yet, would be called old. So never cut later than the previous successful poll's
        # start (less a margin for indexing delay); the seen-store already stops a mail being offered twice, and a
        # poll that failed does not advance that timestamp, so the failed interval is covered too (review S2-04).
        cutoff_time = user_now - timedelta(seconds=self._poll_interval)
        if previous_poll_timestamp is not None:
            cutoff_time = min(cutoff_time, previous_poll_timestamp - timedelta(seconds=LOOKBACK_MARGIN_SECONDS))

        composio_user_id = get_active_gmail_user_id()
        if not composio_user_id:
            if not self._warned_not_connected:
                logger.warning("Gmail is not connected; the important email watcher is not polling")
                self._warned_not_connected = True
            return
        self._warned_not_connected = False

        # Gmail's `newer_than:` has no minutes unit (`m` means months), so use an epoch cutoff.
        # The window is never shorter than one poll interval, or mail arriving between two polls would not be queried.
        lookback_seconds = max(self._lookback_minutes * 60.0, self._poll_interval + LOOKBACK_MARGIN_SECONDS)
        lookback_start = poll_started_at - timedelta(seconds=lookback_seconds)
        query = f"label:INBOX after:{int(lookback_start.timestamp())}"
        arguments = {
            "query": query,
            "include_payload": True,
            "max_results": DEFAULT_MAX_RESULTS,
        }

        try:
            # The Composio SDK blocks; in a thread, the server keeps answering while Gmail is slow.
            raw_result = await asyncio.to_thread(
                execute_gmail_tool, "GMAIL_FETCH_EMAILS", composio_user_id, arguments=arguments
            )
        except Exception as exc:
            logger.warning(
                "Failed to fetch Gmail messages for watcher",
                extra={"error": str(exc)},
            )
            return

        # Cleaning mail is CPU work (HTML parsing, regexes): in a thread, the loop keeps serving between its steps.
        processed_emails, _ = await asyncio.to_thread(
            parse_gmail_fetch_response,
            raw_result,
            query=query,
            cleaner=self._cleaner,
        )

        fetched_ids = {email.id for email in processed_emails}
        self._classify_attempts = {mid: n for mid, n in self._classify_attempts.items() if mid in fetched_ids}

        if not processed_emails:
            logger.debug("No recent Gmail messages found for watcher")
            self._complete_poll(user_now)
            return

        if first_poll:
            self._seen_store.mark_seen(email.id for email in processed_emails)
            logger.info(
                "Important email watcher completed initial warmup",
                extra={"skipped_ids": len(processed_emails)},
            )
            self._complete_poll(user_now)
            return

        unseen_emails: list[ProcessedEmail] = [
            email for email in processed_emails if not self._seen_store.is_seen(email.id)
        ]

        if not unseen_emails:
            logger.info(
                "Important email watcher check complete",
                extra={"emails_reviewed": 0, "surfaced": 0},
            )
            self._complete_poll(user_now)
            return

        unseen_emails.sort(key=lambda email: email.timestamp)

        eligible_emails: list[ProcessedEmail] = []
        aged_emails: list[ProcessedEmail] = []

        for email in unseen_emails:
            email_timestamp = email.timestamp
            if email_timestamp.tzinfo is not None:
                email_timestamp = email_timestamp.astimezone(user_now.tzinfo)
            else:
                email_timestamp = email_timestamp.replace(tzinfo=user_now.tzinfo)

            if email_timestamp < cutoff_time and email.id not in self._classify_attempts:
                aged_emails.append(email)  # (a mail whose classification failed is retried whatever its age)
                continue

            eligible_emails.append(email)

        if not eligible_emails and aged_emails:
            self._seen_store.mark_seen(email.id for email in aged_emails)
            logger.info(
                "Important email watcher check complete",
                extra={
                    "emails_reviewed": len(unseen_emails),
                    "surfaced": 0,
                    "suppressed_for_age": len(aged_emails),
                },
            )
            self._complete_poll(user_now)
            return

        handled_ids, summaries_sent = await self._classify_and_dispatch(eligible_emails)
        processed_ids: list[str] = [email.id for email in aged_emails] + handled_ids

        if processed_ids:
            self._seen_store.mark_seen(processed_ids)

        logger.info(
            "Important email watcher check complete",
            extra={
                "emails_reviewed": len(unseen_emails),
                "surfaced": summaries_sent,
                "suppressed_for_age": len(aged_emails),
            },
        )
        self._complete_poll(user_now)

    async def _classify_and_dispatch(self, emails: list[ProcessedEmail]) -> tuple[list[str], int]:
        """Classify each mail and send the important ones on. Returns (ids to mark seen, summaries sent).

        A mail the classifier could not decide on is not marked seen: it is tried again on the next polls, up to
        ``MAX_CLASSIFY_ATTEMPTS``, so an LLM outage or one bad answer does not make the mail vanish."""

        handled_ids: list[str] = []
        summaries_sent = 0
        for email in emails:
            try:
                summary = await classify_email_importance(email)
            except Exception as exc:
                attempts = self._classify_attempts.get(email.id, 0) + 1
                if attempts < MAX_CLASSIFY_ATTEMPTS:
                    self._classify_attempts[email.id] = attempts
                    logger.warning(
                        "Importance classification failed; will try again on the next poll",
                        extra={"message_id": email.id, "attempt": attempts, "error": str(exc)},
                    )
                    continue
                logger.error(
                    "Importance classification failed repeatedly; giving up on this email",
                    extra={"message_id": email.id, "attempts": attempts, "error": str(exc)},
                )
                self._classify_attempts.pop(email.id, None)
                handled_ids.append(email.id)
                continue
            self._classify_attempts.pop(email.id, None)
            handled_ids.append(email.id)
            if not summary:
                continue

            summaries_sent += 1
            # Non-urgent (FYI) mail is held by the event queue until the next turn.
            await self._dispatch_summary(summary, urgent=getattr(summary, "urgent", True))
        return handled_ids, summaries_sent

    async def _dispatch_summary(self, summary: str, urgent: bool = True) -> None:
        from ..conversation.event_queue import InboundEvent, submit

        try:
            contextualized = f"Important email watcher notification:\n{summary}"
            # Non-urgent alerts are held by the event queue and ride along with the next turn.
            await submit(InboundEvent(kind="watcher", text=contextualized, urgent=urgent))
        except Exception as exc:  # pragma: no cover - defensive
            logger.error(
                "Failed to dispatch important email summary",
                extra={"error": str(exc)},
            )


_watcher_instance: ImportantEmailWatcher | None = None


def get_important_email_watcher() -> ImportantEmailWatcher:
    global _watcher_instance
    if _watcher_instance is None:
        _watcher_instance = ImportantEmailWatcher()
    return _watcher_instance


__all__ = ["ImportantEmailWatcher", "get_important_email_watcher"]
