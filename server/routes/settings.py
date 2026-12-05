from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from ..services.gmail import get_important_email_watcher, switch_gmail_backend
from ..services.runtime_settings import (
    GMAIL_BACKENDS,
    MAX_WATCHER_POLL_SECONDS,
    MIN_WATCHER_POLL_SECONDS,
    get_runtime_settings,
    update_runtime_settings,
)

router = APIRouter(prefix="/settings", tags=["settings"])


class RuntimeSettingsUpdate(BaseModel):
    """Partial update: only the fields that are present change."""

    model_config = ConfigDict(extra="forbid")

    gmail_backend: Optional[Literal["composio", "mock"]] = None
    watcher_poll_seconds: Optional[float] = Field(
        default=None, ge=MIN_WATCHER_POLL_SECONDS, le=MAX_WATCHER_POLL_SECONDS
    )


class RuntimeSettingsResponse(BaseModel):
    ok: bool = True
    gmail_backend: Literal["composio", "mock"]
    watcher_poll_seconds: float
    # Limits the UI needs to validate its input against.
    gmail_backends: List[str]
    min_watcher_poll_seconds: float
    max_watcher_poll_seconds: float


def _current() -> RuntimeSettingsResponse:
    current = get_runtime_settings()
    return RuntimeSettingsResponse(
        gmail_backend=current.gmail_backend,  # type: ignore[arg-type]
        watcher_poll_seconds=current.watcher_poll_seconds,
        gmail_backends=list(GMAIL_BACKENDS),
        min_watcher_poll_seconds=MIN_WATCHER_POLL_SECONDS,
        max_watcher_poll_seconds=MAX_WATCHER_POLL_SECONDS,
    )


@router.get("", response_model=RuntimeSettingsResponse)
# Current runtime settings (stored value, else env, else default)
async def get_settings_route() -> RuntimeSettingsResponse:
    return _current()


@router.put("", response_model=RuntimeSettingsResponse)
# Partial update; a Gmail backend change takes effect immediately and a new poll rate wakes the watcher
async def put_settings_route(payload: RuntimeSettingsUpdate) -> RuntimeSettingsResponse:
    before = get_runtime_settings()

    if payload.watcher_poll_seconds is not None and payload.watcher_poll_seconds != before.watcher_poll_seconds:
        update_runtime_settings({"watcher_poll_seconds": payload.watcher_poll_seconds})
        get_important_email_watcher().wake()

    if payload.gmail_backend is not None and payload.gmail_backend != before.gmail_backend:
        switch_gmail_backend(payload.gmail_backend)

    return _current()
