"""Aggregate execution agent tool schemas and registries."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..tasks import build_task_schemas, get_task_registry
from . import gmail, history, triggers


# Return OpenAI/OpenRouter-compatible tool schemas
def build_tool_schemas() -> list[dict[str, Any]]:
    """Return OpenAI/OpenRouter-compatible tool schemas."""

    return [
        *gmail.build_schemas(),
        *build_task_schemas(),
        *triggers.build_schemas(),
        *history.build_schemas(),
    ]


# Return Python callables for executing tools by name
def get_tool_registry(agent_name: str) -> dict[str, Callable[..., Any]]:
    """Return Python callables for executing tools by name."""

    registry: dict[str, Callable[..., Any]] = {}
    registry.update(gmail.build_registry(agent_name))
    registry.update(get_task_registry(agent_name))
    registry.update(triggers.build_registry(agent_name))
    registry.update(history.build_registry(agent_name))
    return registry


__all__ = [
    "build_tool_schemas",
    "get_tool_registry",
]
