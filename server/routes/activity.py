"""QA activity feed: everything OpenPoke did, one row per line of meaning (see services/activity.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..services.activity import DEFAULT_LIMIT, MAX_LIMIT, CursorError, build_feed, get_detail

router = APIRouter(prefix="/activity", tags=["activity"])


@router.get("", summary="Activity rows since a cursor, with per-turn rollups")
def activity_feed(
    after: str | None = Query(None, description="Cursor from the previous response; omit for the latest rows"),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    background: bool = Query(
        False, description="Include the important email watcher's mailbox polls and classifier calls"
    ),
) -> dict[str, Any]:
    try:
        return build_feed(after=after, limit=limit, background=background)
    except CursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{row_id}", summary="Full detail for one activity row")
def activity_detail(row_id: str) -> dict[str, Any]:
    detail = get_detail(row_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="activity row not found")
    return detail


__all__ = ["router"]
