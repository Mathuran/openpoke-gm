"""QA state drawer: what OpenPoke remembers right now (core memory, agent directory, triggers).

Read-only. Each part is read through the module's own singleton, so the drawer shows exactly
what the agents see; a part that fails to load comes back as an error string instead of
failing the whole response.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter

from ..logging_config import logger

router = APIRouter(prefix="/state", tags=["state"])


def _memory() -> dict[str, Any]:
    from ..services.conversation.core_memory import get_core_memory

    return {"text": get_core_memory().render()}


def _agents() -> list[dict[str, Any]]:
    from ..services.execution.directory import get_agent_directory

    records = sorted(get_agent_directory().all(), key=lambda r: r.last_used_at, reverse=True)
    return [
        {
            "name": r.name,
            "status": r.status,
            "summary": r.summary or r.description,
            "aliases": list(r.aliases),
            "entities": list(r.entities),
            "use_count": r.use_count,
            "created_at": r.created_at.isoformat(),
            "last_used_at": r.last_used_at.isoformat(),
        }
        for r in records
    ]


def _triggers() -> list[dict[str, Any]]:
    from ..services.triggers import get_trigger_service

    return [t.model_dump() for t in get_trigger_service().list_all_triggers()]


def _safe(name: str, read: Callable[[], Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "data": read()}
    except Exception as exc:  # the drawer must render even if one store is broken
        logger.warning("state route: %s failed", name, extra={"error": str(exc)})
        return {"ok": False, "error": str(exc)}


@router.get("", summary="Core memory, agent directory and triggers")
def get_state() -> dict[str, Any]:
    return {
        "memory": _safe("memory", _memory),
        "agents": _safe("agents", _agents),
        "triggers": _safe("triggers", _triggers),
    }


__all__ = ["router"]
