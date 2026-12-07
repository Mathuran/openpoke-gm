"""Gmail-related service helpers."""

from .client import (
    disconnect_account,
    execute_gmail_tool,
    fetch_status,
    get_active_gmail_user_id,
    initiate_connect,
    prepare_gmail_backend,
    switch_gmail_backend,
)
from .importance_classifier import classify_email_importance
from .important_email_watcher import ImportantEmailWatcher, get_important_email_watcher
from .processing import EmailTextCleaner, ProcessedEmail, parse_gmail_fetch_response
from .seen_store import GmailSeenStore

__all__ = [
    "EmailTextCleaner",
    "GmailSeenStore",
    "ImportantEmailWatcher",
    "ProcessedEmail",
    "classify_email_importance",
    "disconnect_account",
    "execute_gmail_tool",
    "fetch_status",
    "get_active_gmail_user_id",
    "get_important_email_watcher",
    "initiate_connect",
    "parse_gmail_fetch_response",
    "prepare_gmail_backend",
    "switch_gmail_backend",
]
