"""Avatar stream: what the execution agents are doing in the background, as server-sent events (see services/avatar.py)."""

from __future__ import annotations

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from ..config import get_settings
from ..services.avatar import event_stream, get_avatar_bus

router = APIRouter(prefix="/avatar", tags=["avatar"])


@router.get("/events", summary="Server-sent events: the background work the avatar acts out")
async def avatar_events(
    request: Request,
    after: str | None = Query(None, description="Resume after this event id (the browser sends Last-Event-ID itself)"),
    last_event_id: str | None = Header(None),
) -> StreamingResponse:
    stream = event_stream(
        get_avatar_bus(),
        after=after if after is not None else last_event_id,
        is_disconnected=request.is_disconnected,
        mock=get_settings().avatar_mock,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


__all__ = ["router"]
