"""search_agent_history: BM25 over the current agent's own log."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from server.services.execution import get_execution_agent_log_store
from server.services.execution.history import search_entries

from ..agent import truncate_middle

_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_agent_history",
            "description": "Search your own earlier history (requests, actions, tool results, responses) beyond the recent entries shown in your prompt. Use it when you need an older detail: an email id, an address, what was already sent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Words to look for (names, subjects, addresses, topics).",
                    },
                    "limit": {"type": "integer", "description": "Max results (default 5, max 10)."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    }
]


def build_schemas() -> list[dict[str, Any]]:
    return _SCHEMAS


def search_agent_history(agent_name: str, query: str, limit: int = 5) -> dict[str, Any]:
    entries = list(get_execution_agent_log_store().iter_entries(agent_name))
    hits = search_entries(entries, query, k=max(1, min(int(limit or 5), 10)))
    return {
        "total_entries": len(entries),
        "results": [
            {
                "index": i,
                "type": tag,
                "timestamp": ts,
                "content": truncate_middle(payload, 1500, 1000),
                "score": round(score, 3),
            }
            for i, (tag, ts, payload), score in hits
        ],
    }


def build_registry(agent_name: str) -> dict[str, Callable[..., Any]]:
    return {"search_agent_history": partial(search_agent_history, agent_name)}
